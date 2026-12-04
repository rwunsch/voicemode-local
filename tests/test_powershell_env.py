"""A Windows PowerShell 5.1 child never inherits PowerShell 7's PSModulePath (2026-12-04).

PowerShell 7 puts its own module folders first in PSModulePath. A powershell.exe (5.1) started
from it inherits them, loads 7's Microsoft.PowerShell.Utility first, and then knows no
Get-FileHash (pill-windows.ps1's WebView2 check), Invoke-RestMethod or Start-Process: 13 tests
failed that way on a Windows VM run from pwsh 7. Reproduced from WSL here (n=1 each): with a
pwsh-7-like PSModulePath, Get-FileHash "is not recognized"; with none, 5.1 builds its own default
and finds it. A Windows process started from WSL takes its environment from the wsl.exe that
started the session, so from WSL the variable is passed empty through WSLENV (also measured: 5.1
then builds its default).

The one helper is vml_supervisor.procs.powershell_env; voice_pill_state.powershell_env is its
copy for the code installed into voice_mode, which cannot import vml_supervisor. These checks run
on Linux; tests/test_pill_windows_native_windows.py runs the real thing on Windows.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from vml_supervisor import procs, services

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
sys.path.insert(0, str(PATCHES))


def _load(name, alias):
    spec = importlib.util.spec_from_file_location(alias, PATCHES / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


st = _load("voice_pill_state", "voice_pill_state")
pa = _load("pill_autostart", "pill_autostart")
sd = _load("stall_diagnose", "stall_diagnose_psenv")

PWSH7 = (r"C:\Users\u\Documents\PowerShell\Modules;C:\Program Files\PowerShell\Modules;"
         r"c:\program files\powershell\7\Modules;C:\WINDOWS\system32\WindowsPowerShell\v1.0\Modules")
CASES = [
    {"Path": r"C:\Windows", "PSModulePath": PWSH7},
    {"Path": r"C:\Windows", "psmodulepath": PWSH7, "PSMODULEPATH": "x"},
    {"PATH": "/usr/bin"},
    {"PATH": "/usr/bin", "WSLENV": "FOO/p:BAR"},
    {"PATH": "/usr/bin", "WSLENV": "PSModulePath/l:FOO", "PSModulePath": PWSH7},
]


def _no_module_path(env):
    return not [k for k in env if k.upper() == "PSMODULEPATH"]


@pytest.mark.parametrize("helper", [procs.powershell_env, st.powershell_env], ids=["procs", "voice_pill_state"])
@pytest.mark.parametrize("case", CASES)
def test_native_windows_drops_the_variable_and_keeps_the_rest(helper, case):
    before = dict(case)
    out = helper(case, windows=True)
    assert _no_module_path(out)
    assert {k: v for k, v in out.items()} == {k: v for k, v in case.items() if k.upper() != "PSMODULEPATH"}
    assert case == before   # the caller's dict is not changed


@pytest.mark.parametrize("helper", [procs.powershell_env, st.powershell_env], ids=["procs", "voice_pill_state"])
@pytest.mark.parametrize("case", CASES)
def test_from_wsl_the_variable_goes_empty_through_wslenv_once(helper, case):
    out = helper(case, windows=False)
    assert out["PSModulePath"] == ""
    assert [k for k in out if k.upper() == "PSMODULEPATH"] == ["PSModulePath"]
    names = out["WSLENV"].split(":")
    assert [n for n in names if n.split("/")[0].upper() == "PSMODULEPATH"] == ["PSModulePath"]
    kept = [n for n in case.get("WSLENV", "").split(":") if n and n.split("/")[0].upper() != "PSMODULEPATH"]
    assert [n for n in names if n != "PSModulePath"] == kept
    assert helper(out, windows=False) == out   # again: no second entry


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("case", CASES)
def test_the_copies_agree(case, windows):
    want = procs.powershell_env(case, windows=windows)
    assert st.powershell_env(case, windows=windows) == want
    assert _conftest_rule()(case, windows=windows) == want


def _conftest_rule():
    """conftest's _without_module_path, compiled alone: importing conftest again would rerun its
    session-wide isolation, and "conftest" in sys.modules may be another folder's."""
    import ast
    tree = ast.parse((Path(__file__).with_name("conftest.py")).read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_without_module_path")
    space = {}
    exec(compile(ast.Module([node], []), "conftest.py", "exec"), space)
    return space["_without_module_path"]


def test_by_default_this_process_environment(monkeypatch):
    monkeypatch.setenv("PSModulePath", PWSH7)
    monkeypatch.setenv("VML_PSENV_MARK", "1")
    for helper in (procs.powershell_env, st.powershell_env):
        out = helper(windows=True)
        assert out["VML_PSENV_MARK"] == "1" and _no_module_path(out)
    assert os.environ["PSModulePath"] == PWSH7


# -- every start of powershell.exe ------------------------------------------------------------------

def test_the_native_windows_pill_window_starts_without_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PSModulePath", PWSH7)
    seen = []
    monkeypatch.setattr(pa.subprocess, "Popen", lambda cmd, **kw: seen.append(kw) or object())
    pa.spawn(["powershell.exe", "-File", "pill-windows.ps1"], "windows", tmp_path / "pill")
    assert seen and _no_module_path(seen[0]["env"])


def test_the_pill_window_from_wsl_starts_with_it_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("PSModulePath", PWSH7)
    monkeypatch.delenv("WSLENV", raising=False)
    seen = []

    def run(cmd, **kw):
        seen.append(kw)
        return subprocess.CompletedProcess(cmd, 0, "4242\n", "")
    monkeypatch.setattr(pa.subprocess, "run", run)
    assert pa.spawn(["powershell.exe", "-Command", "Start-Process powershell.exe"], "wsl", tmp_path / "pill") == 4242
    env = seen[0]["env"]
    assert env["PSModulePath"] == "" and "PSModulePath" in env["WSLENV"].split(":")


def test_the_mac_window_keeps_the_environment_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "upstream_home", lambda: tmp_path / "home")
    seen = []

    def run(cmd, **kw):
        seen.append(kw)
        return subprocess.CompletedProcess(cmd, 0, "4242\n", "")
    monkeypatch.setattr(pa.subprocess, "run", run)
    pa.spawn(["python3", "voice_pill_mac.py"], "macos", tmp_path / "pill")
    assert seen[0].get("env") is None


def test_the_stall_diagnosis_asks_windows_without_it(monkeypatch):
    """Each platform's form: natively on Windows the key is dropped; from WSL (or Linux) it goes
    empty through WSLENV. The Windows run reads the first (it asserted the WSL form and failed
    with KeyError there, 2026-12-04)."""
    monkeypatch.setenv("PSModulePath", PWSH7)
    seen = []
    monkeypatch.setattr(sd.subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)) or
                        subprocess.CompletedProcess(cmd, 0, "", ""))
    sd._run(["powershell.exe", "-NoProfile", "-Command", "Get-Process"], 5)
    sd._run(["ps", "-e"], 5)
    env = seen[0][1]["env"]
    if sys.platform == "win32":
        assert not [k for k in env if k.upper() == "PSMODULEPATH"], env
        assert "PSModulePath" not in env.get("WSLENV", "").split(":")
    else:
        assert env["PSModulePath"] == "" and "PSModulePath" in env["WSLENV"].split(":")
    assert seen[1][1].get("env") is None


def test_supervised_helpers_never_carried_it(monkeypatch):
    """The pill window and the push-to-talk listener start through service_environment, an
    allowlist: already without PSModulePath (read 2026-12-04; this pins it)."""
    monkeypatch.setattr(services, "WINDOWS", True)
    monkeypatch.setenv("PSModulePath", PWSH7)
    assert _no_module_path(services.service_environment({"VOICEMODE_X": "1"}))
