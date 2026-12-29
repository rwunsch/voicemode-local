"""patches/apply.py and its manifest against a baseline taken from git.

The release-path check: on a scratch venv of pristine voice-mode 9.2.0, apply.py (directly
and through the delegating apply.sh) must leave every file byte-identical, with the same
mode, and print the same log, as apply.py at BASELINE: the finished 9.2.0 port. BASELINE's
patches/ is taken from git, so the comparison is computed, not read from a stored answer.

Change control: a step added since BASELINE is listed below and applied to the baseline's
output, so everything else must still match to the byte. A change to an existing patch
step's output is not listed: it fails here until it is made a new step, or the baseline is
moved on purpose (the next upstream move). Copied modules are laid over the baseline as
they are today, as before: their content changes by design and has its own tests.

The 8.12.0 baseline (apply.sh at 8055781 against apply.py at v1.2.28) is frozen history in
test_baseline_812_history.py.

Run with: VM_SRC=<dir holding pristine voice-mode 9.2.0 sources> pytest tests/test_apply_py.py
"""
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
BASELINE = "f8da2cc"  # the finished 9.2.0 port (B6, 2026-11-29)
BASELINE_VERSION = "9.2.0"  # the pristine voice-mode the baseline is compared on

sys.path.insert(0, str(PATCHES))
import apply as apply_py  # noqa: E402

SOURCES = {
    "control_channel.py": "control_channel.py",
    "control_socket.py": "control_socket.py",
    "core.py": "core.py",
    "simple_failover.py": "simple_failover.py",
    "streaming.py": "streaming.py",
    "audio_player.py": "audio_player.py",
    "server.py": "server.py",
    "tools/converse.py": "converse.py",
    "conch_notify.py": "conch_notify.py",
    "conch_queue.py": "conch_queue.py",
    "conch.py": "conch.py",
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
    return Path(raw)


def _baseline_src():
    """VM_SRC, which must be the voice-mode the baseline was taken on."""
    src = _src()
    version = src / "__version__.py"
    if not version.is_file() or f'__version__ = "{BASELINE_VERSION}"' not in version.read_text(encoding="utf-8"):
        pytest.fail(f"VM_SRC={src} is not pristine voice-mode {BASELINE_VERSION}: the baseline "
                    f"{BASELINE} is compared on that version only")
    return src


def make_venv(root: Path, pyver: str = "python3.12") -> Path:
    """A venv-shaped dir: bin/python is this interpreter, voice_mode is pristine."""
    pkg = root / "venv" / "lib" / pyver / "site-packages" / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    src = _src()
    for rel, name in SOURCES.items():
        if (src / name).is_file():
            shutil.copyfile(src / name, pkg / rel)
    (root / "venv" / "bin").mkdir()
    (root / "venv" / "bin" / "python").symlink_to(sys.executable)
    return root / "venv"


def pkg_of(venv: Path) -> Path:
    return next((venv / "lib").glob("python*/site-packages/voice_mode"))


def state(pkg: Path) -> dict:
    return {p.relative_to(pkg).as_posix(): (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
            for p in sorted(pkg.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def baseline_patches(dest: Path) -> Path:
    """patches/ at BASELINE, with the files its copy steps reach outside it (../ui/pill,
    ../pill-windows.ps1), then today's copied modules laid over it."""
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout: the baseline apply.py cannot be read")
    r = subprocess.run(["git", "-C", str(REPO), "archive", BASELINE, "patches", "ui/pill",
                        "pill-windows.ps1"], capture_output=True)
    assert r.returncode == 0, f"baseline {BASELINE} missing: {r.stderr.decode()}"
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(dest, filter="data")
    return current_modules(dest / "patches")


def current_modules(old):
    """Lay today's copied modules (manifest.json "copy" steps) over an old patches/ tree.
    These byte tests check the patching mechanism and the patch steps' output; a module's
    content changes by design and is covered by its own tests."""
    steps = json.loads((PATCHES / "manifest.json").read_text(encoding="utf-8"))["steps"]
    for name in {s["copy"] for s in steps if "copy" in s}:
        (old / name).parent.mkdir(parents=True, exist_ok=True)  # "../ui/pill/..." leave patches/
        shutil.copyfile(PATCHES / name, old / name)
    return old


# Patch steps added to manifest.json on purpose since BASELINE, each applied to the
# baseline's output so everything else must still match to the byte:
# (script, targets, the "(...)" tag its log lines carry). Extend this list, never loosen
# the comparison. Empty at the baseline.
INTENDED_SINCE_BASELINE: list = [
    # In the order the manifests apply them.
    # Windows VM 2026-11-30: voicemode.env written as UTF-8 and read in any encoding
    ("patch_env_file_encoding.py", ["config.py"], "(env file encoding)"),
    # Robert 2026-12-03: 1.2 s of silence ends a turn by default
    ("patch_silence_default.py", ["config.py"], "(silence default)"),
    # review 2026-11-29: the heard log reads VOICEMODE_SAVE_CONVERSATION_TEXT as
    # conversation_text does (environment, then voicemode.env, quotes ignored)
    ("patch_heard_text_setting.py", ["heard.py"], "(heard text setting)"),
    # 2026-11-29: the Voice Orb (PR #8), re-anchored on 9.2.0: measured levels, a
    # playback-scoped click-to-interrupt, and the persistent input-only mute.
    ("patch_voice_orb.py", ["control_channel.py", "control_socket.py", "tools/converse.py",
                            "streaming.py", "audio_player.py", "core.py"], "(voice orb)"),
    ("patch_mic_mute.py", ["tools/converse.py"], "(mic mute)"),
    # per chat (docs/voice-pill/per-chat-interface.md, 2026-11-29)
    ("patch_session_label_override.py", ["tools/converse.py"], "(session label override)"),
    ("patch_spoken_name.py", ["tools/converse.py"], "(spoken name)"),
    # Owner 2026-12-07: converse's description asks for the echo lines again (9.2.0 dropped them, VM-2442)
    ("patch_echo_in_chat.py", ["tools/converse.py"], "(echo in chat)"),
    # Review 2026-12-15: the voice-fallback stand-in goes to local servers only (first written
    # into patch_voice_fallback.py's output, which change control refuses; now its own step)
    ("patch_voice_fallback_route.py", ["simple_failover.py"], "(voice fallback route)"),
    # dictation standalone (2026-12-15): the recorder leaves a listening heartbeat
    ("patch_listening_beat.py", ["tools/converse.py"], "(listening beat)"),
]
# Modules added as "copy" steps since BASELINE (their "to" names). Empty at the baseline.
INTENDED_COPIES_SINCE_BASELINE: list = [
    "ui/pill/orb-pill.css", "ui/pill/orb-pill.js", "ui/pill/orb-felix.png",
    "ui/pill/orb-felix-motion.webp", "ui/pill/spectrum.js", "ui/pill/spectrum.NOTICES.txt",
    # dictation (2026-12-04): shortcut names
    "hotkeys.py",
    # dictation (2026-12-04): recording rules and live words
    "dictation_core.py",
    # dictation (2026-12-04): the dictation turn
    "dictation.py",
    # dictation (2026-12-04): the helper's status client, for the pill
    "dictation_client.py",
    # dictation standalone (2026-12-15): voice state from another voice home, read only
    "dictation_voice_home.py",
    # dictation standalone (2026-12-29): the Mac's keys and writing
    "dictation_macos.py",
    # dictation standalone (2026-12-29): the Mac's own word box
    "dictation_box_macos.py",
]


def apply_intended(pkg: Path) -> None:
    sources = {s["to"]: s["copy"] for s in json.loads(
        (PATCHES / "manifest.json").read_text(encoding="utf-8"))["steps"] if "copy" in s}
    for name in INTENDED_COPIES_SINCE_BASELINE:
        (pkg / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PATCHES / sources[name], pkg / name)
    for script, targets, _tag in INTENDED_SINCE_BASELINE:
        for rel in targets:
            r = subprocess.run([sys.executable, str(PATCHES / script), str(pkg / rel)],
                               capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
            assert r.returncode == 0, r.stdout + r.stderr


def without_intended_log(out: str) -> str:
    copied = tuple(f"[patches] installed {name}" for name in INTENDED_COPIES_SINCE_BASELINE)
    tags = tuple(tag for _script, _targets, tag in INTENDED_SINCE_BASELINE)
    return "".join(line for line in out.splitlines(keepends=True)
                   if not any(tag in line for tag in tags) and not line.strip().startswith(copied))


def hardlink_core(venv: Path, outside: Path) -> None:
    os.link(pkg_of(venv) / "core.py", outside)


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    _baseline_src()
    root = tmp_path_factory.mktemp("baseline")
    venv = make_venv(root)
    old = baseline_patches(root / "old")
    r = subprocess.run([sys.executable, str(old / "apply.py"), str(venv)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    apply_intended(pkg_of(venv))
    return root, venv, r.stdout


def test_apply_py_is_byte_identical_to_the_baseline(baseline, tmp_path):
    _, old_venv, _ = baseline
    venv = make_venv(tmp_path)
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), str(venv)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    old, new = state(pkg_of(old_venv)), state(pkg_of(venv))
    assert sorted(old) == sorted(new)
    assert [k for k in old if old[k] != new[k]] == []


def test_delegating_apply_sh_is_byte_identical_to_the_baseline(baseline, tmp_path):
    _, old_venv, old_out = baseline
    venv = make_venv(tmp_path)
    r = subprocess.run(["bash", str(PATCHES / "apply.sh"), str(venv)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert state(pkg_of(old_venv)) == state(pkg_of(venv))
    # Same log too, once the venv paths are made comparable.
    assert without_intended_log(r.stdout).replace(str(venv), "<venv>") == old_out.replace(str(old_venv), "<venv>")


def test_hardlinks_are_broken_before_patching(tmp_path):
    pristine_core = (_src() / "core.py").read_bytes()
    venv = make_venv(tmp_path)
    link = tmp_path / "core_link.py"
    hardlink_core(venv, link)
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), str(venv)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"[patches] unshared hardlink: {pkg_of(venv) / 'core.py'}" in r.stdout
    assert link.read_bytes() == pristine_core
    assert os.stat(pkg_of(venv) / "core.py").st_nlink == 1
    assert os.stat(link).st_nlink == 1


def test_every_patch_target_is_unshared_first():
    m = json.loads((PATCHES / "manifest.json").read_text(encoding="utf-8"))
    targets = {t for s in m["steps"] if "patch" in s for t in s["targets"]}
    assert targets <= set(m["unshare"])


def test_manifest_names_only_files_that_exist():
    m = json.loads((PATCHES / "manifest.json").read_text(encoding="utf-8"))
    for s in m["steps"]:
        name = s.get("patch") or s["copy"]
        assert (PATCHES / name).is_file(), name


def test_a_missing_listed_file_is_an_error_not_a_skip(tmp_path):
    pkg = tmp_path / "voice_mode"
    pkg.mkdir()
    manifest = {"unshare": [], "steps": [{"copy": "no_such_module.py", "to": "x.py"}]}
    out = io.StringIO()
    assert apply_py.run(pkg, manifest, out=out) != 0
    assert "no_such_module.py" in out.getvalue()


def test_stops_at_the_first_failing_patch(tmp_path):
    pkg = tmp_path / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    (pkg / "tools" / "converse.py").write_text("x = 1\n")
    manifest = {"unshare": [], "steps": [
        {"patch": "patch_listen_overrun.py", "targets": ["tools/converse.py"]},
        {"copy": "ptt_core.py", "to": "ptt_core.py"},
    ]}
    assert apply_py.run(pkg, manifest, out=io.StringIO()) != 0
    assert not (pkg / "ptt_core.py").exists()


def test_finds_the_package_in_both_venv_layouts(tmp_path):
    posix = tmp_path / "a" / "lib" / "python3.11" / "site-packages" / "voice_mode"
    win = tmp_path / "b" / "Lib" / "site-packages" / "voice_mode"
    posix.mkdir(parents=True)
    win.mkdir(parents=True)
    assert apply_py.find_package(tmp_path / "a") == posix
    assert apply_py.find_package(tmp_path / "b") == win
    assert apply_py.find_package(tmp_path / "c") is None


def test_apply_sh_delegates_to_apply_py():
    text = (PATCHES / "apply.sh").read_text()
    assert '"$SCRIPT_DIR/apply.py"' in text
    assert "patch_" not in text.split("set -euo pipefail", 1)[1]
