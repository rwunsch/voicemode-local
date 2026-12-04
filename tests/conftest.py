"""Shared pytest hooks.

Tests that need the pristine voice-mode sources (9.2.0 on this branch) skip when VM_SRC is
not set ("VM_SRC not set ..."; on Windows "VML_APPLY_SRC ... not set", which the runner
derives from VM_SRC). VM812_SRC, its name while it held 8.12.0, is still accepted: it is
copied to VM_SRC right here, before any test module reads it. A skipped patch check looks
like a passed run, so (the same for VM_HISTORY_SRC, the pristine 8.12.0 sources of the
frozen baselines in test_baseline_812_history.py):

  VOICEMODE_RELEASE_CHECK=1   each such skip becomes a failure with a clear message
  otherwise                   the skips stay, and a loud warning ends the run

No test may reach a real Claude Code session. session_wake finds sessions, and the
messaging socket paths it would write to, only through <claude dir>/sessions
(CLAUDE_CONFIG_DIR, else ~/.claude). So CLAUDE_CONFIG_DIR is pointed at an empty
session-wide temp dir right here, when conftest is imported: before any test module
imports the code under test, and still in force in module- and session-scoped
fixtures, child processes, and threads that outlive a test's teardown. The per-test
fixture below then gives each test its own empty dir inside that tree.
tests/test_test_isolation.py guards it (2026-11-19).

The user's home the same way (2026-12-04): HOME and USERPROFILE (Windows' Path.home() reads
USERPROFILE, not HOME), and on Windows HOMEDRIVE + HOMEPATH (its fallback without USERPROFILE;
dropped elsewhere), point at <isolation root>/home, and VOICEMODE_BASE_DIR is dropped, so
the pill's state (VOICEMODE_BASE_DIR, else Path.home()/.voicemode) and anything else under
~ lands inside the tree. A Windows VM run had found blocked.json in the real
%USERPROFILE%\\.voicemode\\pill. The real home stays readable for read-only lookups as
VML_TEST_REAL_HOME. The per-test fixture gives each test its own empty home too.
"""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

ISOLATION_ROOT_VAR = "VML_TEST_ISOLATION_ROOT"
_ISOLATION_ROOT = Path(tempfile.mkdtemp(prefix="vml-tests-no-claude-")).resolve()
os.environ[ISOLATION_ROOT_VAR] = str(_ISOLATION_ROOT)
os.environ["CLAUDE_CONFIG_DIR"] = str(_ISOLATION_ROOT / "claude")
REAL_HOME_VAR = "VML_TEST_REAL_HOME"
os.environ.setdefault(REAL_HOME_VAR, str(Path.home()))
_HOME_VARS = ("HOME", "USERPROFILE")


def _home_env(home) -> dict:
    """The home variables for a test home. HOMEDRIVE + HOMEPATH too: Windows' expanduser falls
    back to them when an environment has no USERPROFILE (on Windows they name the test home;
    elsewhere they mean nothing and are dropped, None)."""
    env = dict.fromkeys(_HOME_VARS, str(home))
    if os.name == "nt":
        drive, rest = os.path.splitdrive(str(home))
        env.update(HOMEDRIVE=drive, HOMEPATH=rest)
    else:
        env.update(HOMEDRIVE=None, HOMEPATH=None)
    return env


(_ISOLATION_ROOT / "home").mkdir()
for _name, _value in _home_env(_ISOLATION_ROOT / "home").items():
    if _value is None:
        os.environ.pop(_name, None)
    else:
        os.environ[_name] = _value
# Every VOICEMODE_* setting whose value is a place (state, socket, install root, the interpreter a
# start runs; grep of the product, 2026-12-04): a shell's value would send a test there. Tests that
# need one set it themselves.
PATH_SETTINGS = ("VOICEMODE_BASE_DIR", "VOICEMODE_CONTROL_SOCKET", "VOICEMODE_CONTROL_SOCKET_PATH",
                 "VOICEMODE_PILL_DATA_DIR", "VOICEMODE_HELPER_FAILURES_DIR", "VOICEMODE_PTT_TOKEN_PATH",
                 "VOICEMODE_NATIVE_ROOT", "VOICEMODE_PILL_PYTHON", "VOICEMODE_PILL_BACKEND_PYTHON",
                 "VOICEMODE_BARGE_PYTHON", "VOICEMODE_UV")
for _name in PATH_SETTINGS:
    os.environ.pop(_name, None)

# No test's powershell.exe (Windows PowerShell 5.1) may inherit PowerShell 7's PSModulePath: a run
# started from pwsh 7 otherwise fails every Get-FileHash / Start-Process in a child (13 tests on a
# Windows VM, 2026-12-04). On Windows the variable goes; from WSL, where Windows children take the
# environment of the wsl.exe that started the session, it goes empty through WSLENV. The rule is
# vml_supervisor.procs.powershell_env, inline here because conftest must load on its own (it is
# copied alone by test_conftest_release_check.py); test_powershell_env.py checks they agree and
# sets the variable itself to check the product's own starts.
def _without_module_path(env, windows):
    out = {k: v for k, v in env.items() if k.upper() != "PSMODULEPATH"}
    if not windows:
        names = [n for n in out.get("WSLENV", "").split(":") if n and n.split("/")[0].upper() != "PSMODULEPATH"]
        out["PSModulePath"] = ""
        out["WSLENV"] = ":".join(names + ["PSModulePath"])
    return out


if os.name == "nt" or os.environ.get("WSL_DISTRO_NAME"):
    _clean = _without_module_path(dict(os.environ), windows=os.name == "nt")
    for _name in [k for k in os.environ if k.upper() in ("PSMODULEPATH", "WSLENV")]:
        del os.environ[_name]
    os.environ.update({k: v for k, v in _clean.items() if k.upper() in ("PSMODULEPATH", "WSLENV")})
atexit.register(shutil.rmtree, _ISOLATION_ROOT, ignore_errors=True)

if not os.environ.get("VM_SRC") and os.environ.get("VM812_SRC"):
    os.environ["VM_SRC"] = os.environ["VM812_SRC"]

_NEEDS_SOURCES = ("VM_SRC not set", "VM812_SRC not set", "VML_APPLY_SRC / VML_APPLY_EXPECTED not set",
                  "VM_HISTORY_SRC not set")
_skipped_for_sources = []


def _release_check() -> bool:
    return os.environ.get("VOICEMODE_RELEASE_CHECK") == "1"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if not report.skipped or not any(text in str(report.longrepr) for text in _NEEDS_SOURCES):
        return
    var = "VM_HISTORY_SRC" if "VM_HISTORY_SRC" in str(report.longrepr) else "VM_SRC"
    _skipped_for_sources.append((item.nodeid, var))
    if _release_check():
        report.outcome = "failed"
        report.longrepr = (
            f"{item.nodeid}: VOICEMODE_RELEASE_CHECK=1 but {var} is not set. This test "
            "checks the patches against pristine voice-mode sources and must run "
            f"before a release: set {var} to the folder that holds them.")


def pytest_terminal_summary(terminalreporter):
    if not _skipped_for_sources or _release_check():
        return
    count = len(_skipped_for_sources)
    names = " / ".join(sorted({var for _, var in _skipped_for_sources}))
    terminalreporter.write_sep("!", f"WARNING: {count} test(s) skipped because {names} is not set",
                               red=True, bold=True)
    terminalreporter.write_line("The patch checks against pristine voice-mode sources did NOT run. "
                                f"Set {names}, or VOICEMODE_RELEASE_CHECK=1 to make this fail.",
                                red=True, bold=True)


@pytest.fixture(autouse=True)
def _no_real_claude_sessions(monkeypatch):
    """session_wake reads Claude Code's session registry (CLAUDE_CONFIG_DIR, else
    ~/.claude). Point it at an empty temp dir for every test, so no test can ever
    find, let alone message, a real Claude Code session on this machine. The dir is
    inside the session-wide isolation tree, and teardown restores that tree's dir."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", tempfile.mkdtemp(prefix="no-claude-", dir=_ISOLATION_ROOT))


@pytest.fixture(autouse=True)
def _no_real_home(monkeypatch):
    """Each test its own empty HOME / USERPROFILE inside the isolation tree, and none of the
    PATH_SETTINGS; teardown restores the session-wide ones, also inside the tree."""
    home = tempfile.mkdtemp(prefix="home-", dir=_ISOLATION_ROOT)
    for name, value in _home_env(home).items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    for name in PATH_SETTINGS:
        monkeypatch.delenv(name, raising=False)
