"""Guard: no test can resolve Claude Code's real session registry (2026-11-19).

Stray "Voice queue: your turn..." messages reached real Claude Code sessions during
test runs. session_wake finds sessions through <claude dir>/sessions/<pid>.json
(CLAUDE_CONFIG_DIR, else ~/.claude), and every messaging socket path it would use
comes from those files. conftest's per-test fixture covered code running inside a
test, but not code running at import time, in module- or session-scoped fixtures,
or after a test's teardown (a daemon notify thread, for example): there
CLAUDE_CONFIG_DIR was unset and the lookup fell back to the real ~/.claude.

conftest now points CLAUDE_CONFIG_DIR at a session-wide temp dir when it is
imported, before any test module. These checks fail if any of those places
resolves a path outside that temp tree.

The same for the user's home (2026-12-04). A Windows VM run found blocked.json written into
the real %USERPROFILE%\\.voicemode\\pill: a test child set HOME, which Windows' Path.home()
ignores, and on Linux a threading.Timer could write after a test's monkeypatches were undone.
conftest now also points HOME and USERPROFILE at the isolation tree and drops
VOICEMODE_BASE_DIR at import time, so the pill's state (voice_pill_state: VOICEMODE_BASE_DIR,
else Path.home()/.voicemode) can only land inside it. The checks below fail if any of those
places resolves the pill's home or base outside the tree. They never look at the real home.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("_isolation_session_wake", REPO / "patches" / "session_wake.py")
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)
_st_spec = importlib.util.spec_from_file_location("_isolation_voice_pill_state", REPO / "patches" / "voice_pill_state.py")
st = importlib.util.module_from_spec(_st_spec)
_st_spec.loader.exec_module(st)

ROOT_VAR = "VML_TEST_ISOLATION_ROOT"


def _root():
    raw = os.environ.get(ROOT_VAR)
    assert raw, f"conftest did not set {ROOT_VAR}: the session-wide isolation is missing"
    return Path(raw).resolve()


def _inside(path, root):
    path = Path(path).resolve()
    return path == root or root in path.parents


def _claude_paths():
    return {"claude_dir": sw.claude_dir(), "sessions": sw._sessions_dir(),
            "Path.home()": Path.home(), "~": Path(os.path.expanduser("~")),
            "pill home": st.upstream_home(), "voicemode base": st.voicemode_base(),
            "pill base": st.default_base(),
            **{name: Path(os.environ[name]) for name in ("HOME", "USERPROFILE", "VOICEMODE_BASE_DIR")
               if os.environ.get(name)}}


AT_IMPORT = {"root": os.environ.get(ROOT_VAR), "paths": _claude_paths()}
LATER = {}


def test_the_registry_is_isolated_already_when_test_modules_are_imported():
    assert AT_IMPORT["root"], f"{ROOT_VAR} was not set at import time"
    root = Path(AT_IMPORT["root"]).resolve()
    for name, path in AT_IMPORT["paths"].items():
        assert _inside(path, root), f"{name} at import time is {path}, outside {root}"


@pytest.fixture(scope="module")
def module_scoped():
    """Module fixtures are set up before the per-test fixture, and torn down after it."""
    LATER["setup"] = _claude_paths()
    yield
    LATER["teardown"] = _claude_paths()


def test_the_registry_is_isolated_in_a_module_scoped_fixture(module_scoped):
    root = _root()
    for name, path in LATER["setup"].items():
        assert _inside(path, root), f"{name} in a module fixture is {path}, outside {root}"


def test_the_registry_is_isolated_inside_a_test():
    root = _root()
    for name, path in _claude_paths().items():
        assert _inside(path, root), f"{name} inside a test is {path}, outside {root}"


def test_after_a_teardown_the_registry_stays_isolated(monkeypatch):
    # What a daemon thread sees once a test's monkeypatch has been undone.
    root = _root()
    monkeypatch.undo()
    for name, path in _claude_paths().items():
        assert _inside(path, root), f"{name} after teardown is {path}, outside {root}"


def test_a_child_process_inherits_the_isolation():
    root = _root()
    code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('w', sys.argv[1]); "
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.claude_dir())")
    out = subprocess.run([sys.executable, "-c", code, str(REPO / "patches" / "session_wake.py")],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert _inside(out.stdout.strip(), root), out.stdout


def test_this_process_has_no_claude_session_to_find():
    # pytest run from a Claude Code session has that session among its ancestors: with
    # the real registry this would name it. Isolated, there is no registry to find.
    assert sw.claude_pid_for(os.getpid()) is None
    assert not list(sw._sessions_dir().glob("*.json"))


def test_a_pill_note_written_after_a_teardown_stays_isolated(monkeypatch):
    # tests/test_voice_pill_tool.py's timers called st.set_blocked() with no base; one that
    # fired after the teardown wrote into the real ~/.voicemode/pill.
    root = _root()
    monkeypatch.undo()
    # Checked before the write: a failing check must never itself write outside the tree.
    assert _inside(st.default_base() / "blocked.json", root), st.default_base()
    st.set_blocked("isolation check")
    try:
        assert st.blocked()["reason"] == "isolation check"
    finally:
        st.set_blocked(None)


def test_a_child_process_resolves_the_pill_base_inside_the_tree():
    # Windows' Path.home() reads USERPROFILE, not HOME: a child given only HOME used the real one.
    root = _root()
    code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('s', sys.argv[1]); "
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.default_base())")
    out = subprocess.run([sys.executable, "-c", code, str(REPO / "patches" / "voice_pill_state.py")],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert _inside(out.stdout.strip(), root), out.stdout


# -- what a run inherits from the shell (conftest alone, in a scratch folder) -------------------

PROBE = '''
import ntpath, os
from pathlib import Path

ROOT = Path(os.environ["VML_TEST_ISOLATION_ROOT"]).resolve()
AT_IMPORT = dict(os.environ)


def _inside(path):
    path = Path(path).resolve()
    return path == ROOT or ROOT in path.parents


def _check(env):
    names = [n for n in NAMES if env.get(n)]
    bad = [n for n in names if n not in ("HOMEDRIVE", "HOMEPATH")]
    assert not bad, {n: env[n] for n in bad}
    drive, path = env.get("HOMEDRIVE"), env.get("HOMEPATH")
    if drive or path:   # where Windows' expanduser falls back to without USERPROFILE
        assert drive and path and _inside(drive + path), (drive, path)


def test_at_import():
    _check(AT_IMPORT)


def test_inside_a_test():
    _check(os.environ)
'''


def _run_probe(tmp_path, names, **env):
    import shutil
    shutil.copy(REPO / "tests" / "conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_probe.py").write_text(f"NAMES = {names!r}\n" + PROBE, encoding="utf-8")
    run_env = {**os.environ, **env}
    run_env.pop(ROOT_VAR, None)   # the probe's own conftest makes its own tree
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           f"--rootdir={tmp_path}", str(tmp_path)],
                          capture_output=True, text=True, env=run_env, cwd=tmp_path, timeout=120)


def test_a_windows_home_drive_and_path_cannot_lead_to_the_real_profile(tmp_path):
    # Windows' expanduser uses HOMEDRIVE + HOMEPATH when USERPROFILE is missing: a child given an
    # environment without USERPROFILE would otherwise land in the real profile.
    done = _run_probe(tmp_path, ["HOMEDRIVE", "HOMEPATH"], HOMEDRIVE="C:", HOMEPATH="\\Users\\real")
    assert done.returncode == 0, done.stdout + done.stderr


# Every VOICEMODE_* setting whose value is a place: state files, the control socket, the install
# root, the interpreters a start runs (grep of patches/, scripts/, vml_supervisor/, vml_profiles/,
# voicemode-switch, voicemode-mcp, lib/, 2026-12-04). A shell's value would send a test there.
PATH_SETTINGS = ["VOICEMODE_BASE_DIR", "VOICEMODE_CONTROL_SOCKET", "VOICEMODE_CONTROL_SOCKET_PATH",
                 "VOICEMODE_PILL_DATA_DIR", "VOICEMODE_HELPER_FAILURES_DIR", "VOICEMODE_PTT_TOKEN_PATH",
                 "VOICEMODE_NATIVE_ROOT", "VOICEMODE_PILL_PYTHON", "VOICEMODE_PILL_BACKEND_PYTHON",
                 "VOICEMODE_BARGE_PYTHON", "VOICEMODE_UV"]


def test_no_path_setting_of_the_shell_reaches_a_test(tmp_path):
    done = _run_probe(tmp_path, PATH_SETTINGS, **{name: "/real/place" for name in PATH_SETTINGS})
    assert done.returncode == 0, done.stdout + done.stderr
