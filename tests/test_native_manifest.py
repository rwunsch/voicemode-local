"""The native Windows patch list: patches/manifest.windows.json, `apply.py --native-windows`.

Native Windows has no ffmpeg, so it adds FELIX's no-ffmpeg patches (no_ffmpeg_gate,
no_ffmpeg_warning) in FELIX's order relative to ours. FELIX's third, load_scipy_early, was
retired for 9.2.0 (docs/upstream/9.2.0-batches.md, B1). WSL and Mac keep ffmpeg and
patches/manifest.json.

Both manifest files, and what each produces on pristine voice-mode 9.2.0, must not change
by one byte against BASELINE (the finished 9.2.0 port), but for the steps listed as added
since. The 8.12.0 pair (d30ec68 against v1.2.28) is frozen history in
test_baseline_812_history.py.

Run with: VM_SRC=<dir holding pristine voice-mode 9.2.0 sources, server.py included>
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import io
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
BASELINE = "f8da2cc"  # the finished 9.2.0 port (B6, 2026-11-29)
BASELINE_VERSION = "9.2.0"
FELIX_THREE = ["patch_no_ffmpeg_gate.py", "patch_no_ffmpeg_warning.py", "patch_load_scipy_early.py"]
# The two of FELIX's three we still carry. load_scipy_early was retired for 9.2.0, whose
# record_audio_with_silence_detection imports scipy.signal before the stream opens (VM-2254,
# tools/converse.py:1475); FELIX's own copy stays in tests/fixtures/felix_patches/.
FELIX_OURS = ["patch_no_ffmpeg_gate.py", "patch_no_ffmpeg_warning.py"]
# Ours, native only. Runs last. (patch_windows_tempfile.py stood first here until it was retired
# for 9.2.0: upstream #587 closes each temp file before deleting it.)
NATIVE_OURS = ["patch_native_client_folder.py"]
# Modules copied on native Windows only ("to" names): nothing else may differ between the lists.
NATIVE_ONLY_COPIES = ["dictation_windows.py", "dictation_box_windows.py"]
# Modules in the default list only: the Mac installs from it, native Windows never needs them.
DEFAULT_ONLY_COPIES = ["dictation_macos.py", "dictation_box_macos.py"]
SOURCES = {
    "control_channel.py": "control_channel.py", "control_socket.py": "control_socket.py",
    "core.py": "core.py", "simple_failover.py": "simple_failover.py", "streaming.py": "streaming.py",
    "audio_player.py": "audio_player.py",
    "server.py": "server.py", "tools/converse.py": "converse.py", "conch_notify.py": "conch_notify.py",
    "conch_queue.py": "conch_queue.py", "conch.py": "conch.py",
    "config.py": "config.py",
    "tools/configuration_management.py": "configuration_management.py",
    "conversation_logger.py": "conversation_logger.py",
    "provider_discovery.py": "provider_discovery.py",
    "voice_profiles.py": "voice_profiles.py",
    "heard.py": "heard.py",
}


def _src():
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    src = Path(raw)
    for name in SOURCES.values():
        if not (src / name).is_file():
            pytest.fail(f"VM_SRC={src} has no {name}")
    return src


def _tree(root, crlf=False):
    pkg = root / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    for rel, name in SOURCES.items():
        data = (_src() / name).read_bytes()
        (pkg / rel).write_bytes(data.replace(b"\n", b"\r\n") if crlf else data)
    return pkg


def _apply(apply_py, pkg, *extra):
    r = subprocess.run([sys.executable, str(apply_py), "--package-dir", str(pkg), *extra],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    return r


def _files(pkg):
    return {p.relative_to(pkg).as_posix(): p.read_bytes()
            for p in sorted(pkg.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def _baseline_src():
    src = _src()
    version = src / "__version__.py"
    if not version.is_file() or f'__version__ = "{BASELINE_VERSION}"' not in version.read_text(encoding="utf-8"):
        pytest.fail(f"VM_SRC={src} is not pristine voice-mode {BASELINE_VERSION}: the baseline "
                    f"{BASELINE} is compared on that version only")
    return src


def _patches_at(commit, dest):
    """patches/ at commit, with what its copy steps reach outside it, then today's copied
    modules laid over it."""
    data = subprocess.run(["git", "-C", str(REPO), "archive", commit, "patches", "ui/pill",
                           "pill-windows.ps1"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(dest, filter="data")
    return current_modules(dest / "patches")


def current_modules(old):
    """Lay today's copied modules ("copy" steps of both manifests) over an old patches/ tree.
    These byte tests check the patching mechanism and the patch steps' output; a module's
    content changes by design and is covered by its own tests."""
    for manifest in ("manifest.json", "manifest.windows.json"):
        for name in {s["copy"] for s in _steps(manifest) if "copy" in s}:
            (old / name).parent.mkdir(parents=True, exist_ok=True)  # "../ui/pill/..." leave patches/
            shutil.copyfile(PATCHES / name, old / name)
    return old


def _steps(name):
    return json.loads((PATCHES / name).read_text(encoding="utf-8"))["steps"]


# -- both lists: unchanged since BASELINE but for the steps added on purpose --------

# Per manifest file, what was added on purpose since BASELINE; everything else stays
# byte-identical, the file and its output. Extend these lists, never loosen the comparison.
# A change to an existing step's output is not listed: it fails until it is made a new
# step, or the baseline is moved on purpose (the next upstream move). Empty at the baseline.
#   step_lines: the step's line(s) in the manifest file, exactly
#   patches:    (script, targets), applied to the baseline's output
#   copies:     "to" names of added copy steps
#   edits:      (now, before) text edits those additions force on lines already there
# 2026-11-29: the Voice Orb (PR #8), re-anchored on 9.2.0. The same steps in both lists.
ORB_COPIES = [f"ui/pill/{name}" for name in ("orb-pill.css", "orb-pill.js", "orb-felix.png",
                                              "orb-felix-motion.webp", "spectrum.js",
                                              "spectrum.NOTICES.txt")]
ORB_STEP_LINES = [f'    {{"copy": "../{path}", "to": "{path}"}},\n'.encode() for path in ORB_COPIES] + [
    b'    {"patch": "patch_voice_orb.py", "targets": ["control_channel.py", "control_socket.py", "tools/converse.py", "streaming.py", "audio_player.py", "core.py"],\n'
    b'     "why": "measure speaker levels and bind Pill interrupt clicks to one playback"},\n',
    b'    {"patch": "patch_mic_mute.py", "targets": ["tools/converse.py"], "why": "persistent input-only mute closes the microphone and discards audio captured across a toggle"},\n',
]
ORB_PATCHES = [("patch_voice_orb.py", ["control_channel.py", "control_socket.py", "tools/converse.py",
                                       "streaming.py", "audio_player.py", "core.py"]),
               ("patch_mic_mute.py", ["tools/converse.py"])]
# Per chat (docs/voice-pill/per-chat-interface.md, 2026-11-29): two converse steps, in both lists,
# after the Orb's.
PER_CHAT_LINES = [
    b'    {"patch": "patch_session_label_override.py", "targets": ["tools/converse.py"], "why": "per chat: the voice_session_name override under COPILOT_AGENT_SESSION_ID ranks above the Copilot chat title; needs patch_session_name"},\n',
    b'    {"patch": "patch_spoken_name.py", "targets": ["tools/converse.py"], "why": "per chat: the session\'s name is said before its message on its first spoken turn and after another session spoke; needs voice pill"},\n',
]
PER_CHAT_PATCHES = [("patch_session_label_override.py", ["tools/converse.py"]),
                    ("patch_spoken_name.py", ["tools/converse.py"])]
# Owner 2026-12-07: converse's description asks for the echo lines again (9.2.0 dropped them,
# VM-2442); right after patch_spoken_name in both lists.
ECHO_LINES = [
    b'    {"patch": "patch_echo_in_chat.py", "targets": ["tools/converse.py"], "why": "converse\'s description asks the agent to write each spoken turn into the chat as > **Claude (voicemode):** / > **User (voicemode):**; VOICEMODE_ECHO_IN_CHAT=false turns it off, VOICEMODE_ECHO_ASSISTANT_LABEL / VOICEMODE_ECHO_USER_LABEL name the speakers"},\n',
]
ECHO_PATCHES = [("patch_echo_in_chat.py", ["tools/converse.py"])]
# Dictation standalone (2026-12-15): the recorder leaves a listening heartbeat; right after
# patch_echo_in_chat in both lists.
BEAT_LINES = [
    b'    {"patch": "patch_listening_beat.py", "targets": ["tools/converse.py"], "why": "while the recorder listens (VAD loop or fixed-length fallback) a daemon thread leaves a listening heartbeat (pill/listening.json, until = now + 2 s, every 0.5 s) and removes it when the recorder ends, so a Windows dictation helper can tell the microphone is taken; no audio or words"},\n',
]
BEAT_PATCHES = [("patch_listening_beat.py", ["tools/converse.py"])]
# Review 2026-11-29: the heard log reads VOICEMODE_SAVE_CONVERSATION_TEXT as conversation_text
# does; right after patch_heard_text_switch in both lists.
HEARD_LINES = [
    b'    {"patch": "patch_heard_text_setting.py", "targets": ["heard.py"], "why": "VOICEMODE_SAVE_CONVERSATION_TEXT for the heard log read as conversation_text reads it: the environment, then voicemode.env, quotes ignored; needs patch_heard_text_switch"},\n',
]
HEARD_PATCHES = [("patch_heard_text_setting.py", ["heard.py"])]
# Windows VM 2026-11-30: voicemode.env written as UTF-8 and read in any encoding; right after
# patch_git_timeout in both lists.
ENV_ENCODING_LINES = [
    b'    {"patch": "patch_env_file_encoding.py", "targets": ["config.py"], "why": "voicemode.env is written as UTF-8 and read in whatever encoding wrote it: a cp1252 template (multiplication sign) crashed every UTF-8-mode voice server at import on Windows"},\n',
]
ENV_ENCODING_PATCHES = [("patch_env_file_encoding.py", ["config.py"])]
# Robert 2026-12-03: 1.2 s of silence ends a turn by default; right after the line above.
SILENCE_LINES = [
    b'    {"patch": "patch_silence_default.py", "targets": ["config.py"], "why": "a pause of 1.2 s ends the turn by default (upstream: 1.0 s); VOICEMODE_SILENCE_THRESHOLD_MS still wins"},\n',
]
SILENCE_PATCHES = [("patch_silence_default.py", ["config.py"])]
# Review 2026-12-15: the voice-fallback stand-in goes to local servers only; right after
# patch_voice_fallback in both lists (it was first written into that step's output).
ROUTE_LINES = [
    b'    {"patch": "patch_voice_fallback_route.py", "targets": ["simple_failover.py"], "why": "the voice-fallback stand-in is sent to local servers only, none that timed out or refused this turn (never the cloud); needs patch_voice_fallback"},\n',
]
ROUTE_PATCHES = [("patch_voice_fallback_route.py", ["simple_failover.py"])]
# Dictation (2026-12-04): the shortcut names module, a copy step in both lists, right after
# patch_silence_default.
HOTKEYS_LINES = [
    b'    {"copy": "hotkeys.py", "to": "hotkeys.py", "why": "shortcut names for dictation and push-to-talk: ctrl+alt+space written as text, parsed and drawn on key caps"},\n',
    b'    {"copy": "dictation_core.py", "to": "dictation_core.py", "why": "dictation rules with no I/O: when a recording counts, when to ask for live words, what to type"},\n',
    b'    {"copy": "dictation.py", "to": "dictation.py", "why": "the dictation turn: microphone, live words, final recognition and typing, driven by a shortcut; nothing dictated is stored or logged"},\n',
    b'    {"copy": "dictation_client.py", "to": "dictation_client.py", "why": "the dictation helper\'s status, read from its owner-only endpoint (dictation.sock) within 0.3 s; for the pill"},\n',
    b'    {"copy": "dictation_voice_home.py", "to": "dictation_voice_home.py", "why": "dictation\'s voice state from another voice home (VOICEMODE_DICTATE_VOICE_HOME, e.g. the WSL voice seen from Windows), read only, within the 0.3 s press bound; never deletes the other side\'s pause"},\n',
]
# Dictation (2026-12-04): Windows keys and typing, native list only, right after dictation.py.
WINDOWS_DICTATION_LINES = [
    b'    {"copy": "dictation_windows.py", "to": "dictation_windows.py", "why": "dictation on Windows: the shortcut through RegisterHotKey, its release through GetAsyncKeyState, typing through SendInput; native Windows only"},\n',
    # Dictation standalone (2026-12-15, Task 5): the helper's own word box, right after it.
    b'    {"copy": "dictation_box_windows.py", "to": "dictation_box_windows.py", "why": "the dictation helper\'s own word box on Windows: a plain Win32 window drawn with GDI, never activated, click-through, bottom centre of the active monitor; shows Listening, Writing or the problem, the words never leave the process; native Windows only"},\n',
]
# Dictation standalone (2026-12-29, Task 10): Mac keys and writing, default list only, right after
# dictation_voice_home.py.
MAC_DICTATION_LINES = [
    b'''    {"copy": "dictation_macos.py", "to": "dictation_macos.py", "why": "dictation on a Mac: the shortcut through Carbon RegisterEventHotKey (no event tap), pasting with Cmd+V or typing through CGEventPost, the Accessibility check; imports nothing of the Mac until used"},\n''',
    # Task 11: the helper's own word box, right after it.
    b'''    {"copy": "dictation_box_macos.py", "to": "dictation_box_macos.py", "why": "the dictation helper's own word box on a Mac: an AppKit panel that never takes the focus and lets clicks through, bottom centre of the active screen; shows Listening, Writing or the problem, the words never leave the process; imports nothing of the Mac until used"},\n''',
]
ORB_EDITS = [(b'    "streaming.py",\n    "audio_player.py",\n', b'    "streaming.py",\n')]
INTENDED = {
    # patches in the order the manifests apply them
    "manifest.json": {"step_lines": ORB_STEP_LINES + PER_CHAT_LINES + ECHO_LINES + BEAT_LINES + HEARD_LINES + ENV_ENCODING_LINES + SILENCE_LINES + HOTKEYS_LINES + MAC_DICTATION_LINES + ROUTE_LINES,
                      "patches": ENV_ENCODING_PATCHES + SILENCE_PATCHES + HEARD_PATCHES + ORB_PATCHES + PER_CHAT_PATCHES + ECHO_PATCHES + BEAT_PATCHES + ROUTE_PATCHES,
                      "copies": ORB_COPIES + ["hotkeys.py", "dictation_core.py", "dictation.py", "dictation_client.py", "dictation_voice_home.py", "dictation_macos.py", "dictation_box_macos.py"], "edits": ORB_EDITS},
    "manifest.windows.json": {"step_lines": ORB_STEP_LINES + PER_CHAT_LINES + ECHO_LINES + BEAT_LINES + HEARD_LINES + ENV_ENCODING_LINES + SILENCE_LINES + HOTKEYS_LINES + WINDOWS_DICTATION_LINES + ROUTE_LINES,
                              "patches": ENV_ENCODING_PATCHES + SILENCE_PATCHES + HEARD_PATCHES + ORB_PATCHES + PER_CHAT_PATCHES + ECHO_PATCHES + BEAT_PATCHES + ROUTE_PATCHES,
                              "copies": ORB_COPIES + ["hotkeys.py", "dictation_core.py", "dictation.py", "dictation_client.py", "dictation_voice_home.py", "dictation_windows.py", "dictation_box_windows.py"], "edits": ORB_EDITS},
}
LISTS = {"manifest.json": [], "manifest.windows.json": ["--native-windows"]}


@pytest.mark.parametrize("manifest", sorted(INTENDED))
def test_manifest_file_is_unchanged_since_the_baseline(manifest):
    old = subprocess.run(["git", "-C", str(REPO), "show", f"{BASELINE}:patches/{manifest}"],
                         capture_output=True, check=True).stdout
    now = (PATCHES / manifest).read_bytes()
    for lines in INTENDED[manifest]["step_lines"]:
        assert now.count(lines) == 1
        now = now.replace(lines, b"")
    for after, before in INTENDED[manifest]["edits"]:
        assert now.count(after) == 1
        now = now.replace(after, before)
    assert now == old


@pytest.mark.parametrize("manifest", sorted(INTENDED))
def test_output_is_byte_identical_to_the_baseline(tmp_path, manifest):
    _baseline_src()
    old = _patches_at(BASELINE, tmp_path / "old")
    before, now = _tree(tmp_path / "a"), _tree(tmp_path / "b")
    _apply(old / "apply.py", before, *LISTS[manifest])
    for script, targets in INTENDED[manifest]["patches"]:
        for rel in targets:
            r = subprocess.run([sys.executable, str(PATCHES / script), str(before / rel)],
                               capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
            assert r.returncode == 0, r.stdout + r.stderr
    sources = {s["to"]: s["copy"] for s in _steps(manifest) if "copy" in s}
    for name in INTENDED[manifest]["copies"]:
        (before / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PATCHES / sources[name], before / name)
    _apply(PATCHES / "apply.py", now, *LISTS[manifest])
    assert _files(now) == _files(before)
    converse = (now / "tools/converse.py").read_text(encoding="utf-8")
    assert ("FELIX: NO FFMPEG" in converse) == (manifest == "manifest.windows.json")


# -- native Windows ---------------------------------------------------------

def test_native_list_is_the_default_plus_felix_three_in_felixs_place():
    default, native = _steps("manifest.json"), _steps("manifest.windows.json")
    added = [s for s in native if s.get("patch") in FELIX_OURS]
    assert [s["patch"] for s in added] == FELIX_OURS
    ours = [s for s in native if s.get("patch") in NATIVE_OURS]
    assert native[-len(ours):] == ours and [s["patch"] for s in ours] == NATIVE_OURS
    assert ours[0]["targets"] == ["tools/converse.py"]
    # The provider-keys step is deliberately default-only (FELIX never sets a provider key).
    only = [s for s in native if s.get("copy") in NATIVE_ONLY_COPIES]
    assert [s["to"] for s in only] == NATIVE_ONLY_COPIES
    assert [s for s in native if s not in added and s not in ours and s not in only] == \
        [s for s in default if s.get("patch") != "patch_env_provider_keys.py"
         and s.get("copy") not in DEFAULT_ONLY_COPIES]
    # FELIX's order: listen_overrun, simple_failover, then its three (turns_playback_stop
    # stood between the first two until it was retired for 9.2.0).
    names = [s.get("patch") or s.get("copy") for s in native]
    at = names.index("patch_simple_failover.py")
    assert names[at + 1:at + 3] == FELIX_OURS
    targets = {s["patch"]: s["targets"] for s in added}
    assert targets == {"patch_no_ffmpeg_gate.py": ["tools/converse.py"],
                       "patch_no_ffmpeg_warning.py": ["server.py"]}
    unshare = json.loads((PATCHES / "manifest.windows.json").read_text(encoding="utf-8"))["unshare"]
    assert "server.py" in unshare


@pytest.mark.parametrize("crlf", [False, True], ids=["LF", "CRLF"])
def test_native_list_applies_cleanly_and_is_idempotent(tmp_path, crlf):
    pkg = _tree(tmp_path, crlf=crlf)
    _apply(PATCHES / "apply.py", pkg, "--native-windows")
    once = _files(pkg)
    _apply(PATCHES / "apply.py", pkg, "--native-windows")
    assert _files(pkg) == once
    converse = once["tools/converse.py"].decode("utf-8")
    assert "FELIX: NO FFMPEG" in converse and "FELIX: LOAD SCIPY EARLY" not in converse
    assert "FELIX: NO FFMPEG WARNING" in once["server.py"].decode("utf-8")
    for rel in SOURCES:
        data = once[rel]
        if crlf:
            assert b"\n" not in data.replace(b"\r\n", b""), f"{rel} lost its CRLF endings"
        else:
            assert b"\r\n" not in data, rel


def test_native_output_differs_from_default_only_by_felixs_patches_and_the_client_folder(tmp_path):
    default, native = _tree(tmp_path / "d"), _tree(tmp_path / "n")
    _apply(PATCHES / "apply.py", default)
    _apply(PATCHES / "apply.py", native, "--native-windows")
    d, n = _files(default), _files(native)
    assert set(n) == set(d) - set(DEFAULT_ONLY_COPIES) | set(NATIVE_ONLY_COPIES)
    assert {rel for rel in set(d) & set(n) if d[rel] != n[rel]} == {"tools/converse.py", "server.py",
                                                     "config.py", "tools/configuration_management.py"}
    assert "VML: ENV PROVIDER KEYS" in d["config.py"].decode("utf-8")
    assert "VML: ENV PROVIDER KEYS" not in n["config.py"].decode("utf-8")
    # Windows cannot delete an open temp file (WinError 32). Upstream closes first since #587
    # (9.1.0), which is why patch_windows_tempfile.py was retired; this fails if that regresses.
    assert "os.unlink(tmp_file.name)" not in n["core.py"].decode("utf-8")


@pytest.mark.parametrize("script,rel", [("patch_no_ffmpeg_gate.py", "tools/converse.py"),
                                        ("patch_no_ffmpeg_warning.py", "server.py")])
def test_our_copies_keep_crlf(tmp_path, script, rel):
    """The case test_patch_trees marks xfail for FELIX's own scripts, which write LF."""
    pkg = _tree(tmp_path, crlf=True)
    r = subprocess.run([sys.executable, str(PATCHES / script), str(pkg / rel)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    data = (pkg / rel).read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_our_copies_record_provenance():
    for name in FELIX_OURS:
        text = (PATCHES / name).read_text(encoding="utf-8")
        assert "felix-framework" in text and "aea841ffd" in text, name


# -- the ffmpeg check in converse, with no ffmpeg on PATH --------------------

GATE_START = "ffmpeg_available = "
GATE_END = 'return f"❌ Error: {error_msg}"'


def _gate(converse_text):
    """converse's ffmpeg check, lifted out of the function into one we can call."""
    lines = converse_text.replace("\r\n", "\n").split("\n")
    start = next(i for i, l in enumerate(lines) if l.strip().startswith(GATE_START))
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == GATE_END)
    body = textwrap.dedent("\n".join(lines[start:end + 1]))
    body = body.replace("from ..utils.ffmpeg_check import get_install_instructions",
                        "get_install_instructions = lambda: 'install ffmpeg'")
    return "def gate():\n" + textwrap.indent(body, "    ") + "\n    return 'passed'\n"


def _run_gate(converse_text, no_ffmpeg_path, monkeypatch):
    """With PATH holding no ffmpeg: what server.py would set, then converse's check."""
    monkeypatch.setenv("PATH", str(no_ffmpeg_path))
    available = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
    config = type("config", (), {"FFMPEG_AVAILABLE": available})
    namespace = {"voice_mode": type("voice_mode", (), {"config": config}),
                 "logger": type("logger", (), {"error": staticmethod(lambda *a: None)})}
    exec(_gate(converse_text), namespace)
    return available, namespace["gate"]()


def test_ffmpeg_check_passes_without_ffmpeg_on_path_natively(tmp_path, monkeypatch):
    empty = tmp_path / "bin"
    empty.mkdir()
    pristine = (_src() / "converse.py").read_text(encoding="utf-8")
    available, result = _run_gate(pristine, empty, monkeypatch)
    assert available is False                     # the simulated PATH really has no ffmpeg
    assert result.startswith("❌ Error: FFmpeg is required")  # and pristine refuses

    pkg = _tree(tmp_path / "native")
    _apply(PATCHES / "apply.py", pkg, "--native-windows")
    native = (pkg / "tools/converse.py").read_text(encoding="utf-8")
    available, result = _run_gate(native, empty, monkeypatch)
    assert available is False and result == "passed"


@pytest.mark.parametrize("name", FELIX_OURS)
def test_our_copies_fail_loudly_on_drift_and_write_nothing(tmp_path, name):
    target = tmp_path / "target.py"
    target.write_bytes(b"x = 1\r\n")
    r = subprocess.run([sys.executable, str(PATCHES / name), str(target)], capture_output=True, text=True)
    assert r.returncode != 0 and r.stderr.strip()
    assert target.read_bytes() == b"x = 1\r\n"
