"""Every shipped .ps1 that runs on Windows PowerShell 5.1 rebuilds PSModulePath first (2026-12-04).

A powershell.exe (5.1) started from a PowerShell 7 terminal inherits 7's PSModulePath, loads 7's
Microsoft.PowerShell.Utility and then knows no Get-FileHash: pill-windows.ps1 died so right after
fetching WebView2 on a VM run from pwsh 7.7 (Store install). The Python launchers already start
5.1 without the variable (procs.powershell_env), but a user can run a script directly, so each
script defends itself. These checks are static and run on Linux;
tests/test_pill_windows_native_windows.py runs the block and the pill under a real pwsh 7 path.
"""
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BEGIN = "# -- PSModulePath for Windows PowerShell 5.1 (begin)"
END = "# -- PSModulePath for Windows PowerShell 5.1 (end)"
# Module commands: none may run before the block (Microsoft.PowerShell.* modules autoload them).
MODULE_COMMAND = re.compile(r"\b(?:Get|Set|New|Remove|Test|Join|Split|Write|Add|Invoke|Start|Stop|Out|Select|"
                            r"Import|ConvertTo|ConvertFrom|Copy|Move|Resolve|Wait)-[A-Z]\w+")


def shipped_ps1():
    names = subprocess.run(["git", "-C", str(REPO), "ls-files", "*.ps1"], capture_output=True, text=True,
                           check=True).stdout.split()
    return [REPO / n for n in names if "/" not in n]


def runs_on_51(path):
    return not re.search(r"(?im)^#requires\s+-version\s+7", path.read_text(encoding="utf-8-sig"))


def block(text):
    start, end = text.index(BEGIN), text.index(END)
    return text[start:end + len(END)]


def after_param(text):
    """The text after the script's top-level param(...) block."""
    match = re.search(r"(?m)^\[CmdletBinding\(\)\]\s*\nparam\(", text)
    assert match, "no top-level [CmdletBinding()] param( block"
    depth, i = 0, match.end() - 1
    while True:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        i += 1
        if depth == 0:
            return text[i:]


SCRIPTS = [p for p in shipped_ps1() if runs_on_51(p)]


def test_the_scripts_are_found():
    names = {p.name for p in SCRIPTS}
    assert {"install.ps1", "pill-windows.ps1", "ptt-listener-windows.ps1"} <= names, names
    assert "voicemode-services.ps1" not in names   # #requires -Version 7.0: never runs on 5.1


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_the_block_is_the_first_statement_after_param(path):
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    assert BEGIN in text and END in text, f"{path.name} lacks the PSModulePath block"
    rest = after_param(text)
    code = [line for line in rest.split("\n") if line.strip()]
    assert code[0].strip() == BEGIN, f"{path.name}: first after param() is {code[0]!r}"


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_the_block_is_the_same_everywhere(path):
    ours = block(path.read_text(encoding="utf-8-sig").replace("\r\n", "\n"))
    first = block((REPO / "pill-windows.ps1").read_text(encoding="utf-8-sig").replace("\r\n", "\n"))
    assert ours == first


def test_the_block_runs_no_module_command():
    """It runs before the module path is right: .NET and the language only."""
    code = "\n".join(line for line in block((REPO / "pill-windows.ps1").read_text(encoding="utf-8")).split("\n")
                     if not line.lstrip().startswith("#"))
    assert not MODULE_COMMAND.findall(code), MODULE_COMMAND.findall(code)
    assert "PSEdition -ne 'Core'" in code   # PowerShell 7 keeps its own path
