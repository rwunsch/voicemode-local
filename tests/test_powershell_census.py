"""Census: every product start of Windows PowerShell goes through the PSModulePath helper (2026-12-04).

conftest clears PSModulePath for the whole test process, so a new call site that starts
powershell.exe (or pwsh) with the inherited environment would pass every test and still break
under a pwsh 7 parent (tests/test_powershell_env.py). This reads the product instead:

- Python (patches/, scripts/, vml_supervisor/, vml_profiles/, lib/): every function or module body
  whose code (not its docstring or comments) names PowerShell is either a start that builds its
  environment with powershell_env / _powershell_env, or on ALLOWED with the reason it needs none.
- Shell (voicemode-switch, voicemode-mcp, lib/*.sh, scripts/*.sh): every powershell.exe / pwsh run
  goes through win_powershell, apart from `command -v` probes and the helper's own line.

An entry on ALLOWED that no longer names PowerShell fails too, so the list cannot go stale.
"""
import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PYTHON_DIRS = ("patches", "scripts", "vml_supervisor", "vml_profiles", "lib")
SHELL_FILES = ("voicemode-switch", "voicemode-mcp")
NAMES_IT = re.compile(r"powershell|pwsh", re.I)
HELPERS = {"powershell_env", "_powershell_env"}
STARTS = {"run", "Popen", "call", "check_call", "check_output", "_detach", "detach", "_cmd", "spawn"}

# (file, function or "<module>") -> why it names PowerShell without building the environment itself.
ALLOWED = {
    ("patches/pill_autostart.py", "platform_kind"): "only asks whether powershell.exe is on PATH",
    ("patches/pill_autostart.py", "windows_powershell"): "the path; spawn() starts it with powershell_env",
    ("patches/pill_autostart.py", "start_command"): "the command; spawn() starts it with powershell_env",
    ("patches/stall_diagnose.py", "collect_windows_host"): "runs through _run, which applies _powershell_env",
    ("vml_profiles/claude.py", "powershell"): "the path, for optional_command",
    ("vml_profiles/claude.py", "optional_command"): "the command; vml_supervisor.helpers starts it with "
                                                    "service_environment, an allowlist without PSModulePath",
    ("scripts/windows/voicemode_native.py", "<module>"): "re-exports vml_profiles' powershell()",
    ("patches/stall_diagnose.py", "_host_suspects"): "report text only",
    ("patches/stall_diagnose.py", "diagnose"): "report text only",
    ("vml_supervisor/host.py", "_found_late"): "result text only (PowerShell timed out)",
}


def _python_files():
    for folder in PYTHON_DIRS:
        root = REPO / folder
        if root.is_dir():
            yield from sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _code_nodes(body):
    """body without a leading docstring."""
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def _names_powershell(nodes) -> bool:
    for node in nodes:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and NAMES_IT.search(sub.value):
                return True
            if isinstance(sub, ast.Name) and sub.id in ("powershell", "windows_powershell"):
                return True
            if isinstance(sub, ast.Attribute) and sub.attr in ("powershell", "windows_powershell"):
                return True
    return False


def _calls(nodes, names) -> bool:
    for node in nodes:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                f = sub.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if name in names:
                    return True
    return False


def _scopes(tree):
    """(name, code nodes) of every function, and of the module's own statements."""
    top = [n for n in _code_nodes(tree.body) if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                    ast.ClassDef))]
    yield "<module>", top
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inner = [n for n in _code_nodes(node.body)
                     if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            yield node.name, inner


def python_census():
    """{(file, scope): "helper" | "start without helper" | "names it"} for every scope naming PowerShell."""
    found = {}
    for path in _python_files():
        rel = path.relative_to(REPO).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for scope, nodes in _scopes(tree):
            if not _names_powershell(nodes):
                continue
            if _calls(nodes, HELPERS):
                found[(rel, scope)] = "helper"
            elif _calls(nodes, STARTS):
                found[(rel, scope)] = "start without helper"
            else:
                found[(rel, scope)] = "names it"
    return found


def test_every_python_start_of_powershell_builds_its_environment_with_the_helper():
    census = python_census()
    assert census, "the census found no PowerShell at all: the scan is broken"
    bad = {key: kind for key, kind in census.items() if kind != "helper" and key not in ALLOWED}
    assert not bad, ("PowerShell named outside the helper; start it with powershell_env (vml_supervisor."
                     f"procs, or voice_pill_state's copy) or add it to ALLOWED with the reason: {bad}")


def test_the_allowlist_is_not_stale():
    census = python_census()
    stale = [key for key in ALLOWED if key not in census]
    assert not stale, f"ALLOWED names scopes that no longer name PowerShell: {stale}"
    helped = [key for key in ALLOWED if census.get(key) == "helper"]
    assert not helped, f"these build the environment with the helper now; drop them from ALLOWED: {helped}"


def test_the_allowed_starters_really_use_the_helper():
    """The reasons above point at a starter; that starter must still do what the reason says."""
    def body(rel, name):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name).body
    assert _calls(body("patches/pill_autostart.py", "spawn"), HELPERS)
    assert _calls(body("patches/stall_diagnose.py", "_run"), HELPERS)
    keep = (REPO / "vml_supervisor" / "services.py").read_text(encoding="utf-8")
    keep = keep[keep.index("_WINDOWS_KEEP = ("):]
    assert "PSMODULEPATH" not in keep[:keep.index(")")].upper()


SHELL_RUN = re.compile(r"(?<![\w-])(powershell\.exe|pwsh(?:\.exe)?)(?![\w.-])", re.I)


def _shell_files():
    for name in SHELL_FILES:
        if (REPO / name).is_file():
            yield REPO / name
    for folder in ("lib", "scripts"):
        yield from sorted((REPO / folder).glob("*.sh"))


def shell_offenders():
    bad = []
    for path in _shell_files():
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            code = line.split(" #", 1)[0]
            if code.lstrip().startswith("#"):
                continue
            for match in SHELL_RUN.finditer(code):
                before = code[:match.start()]
                if re.search(r"command -v\s+$", before):            # a probe, not a run
                    continue
                if re.search(r"^\s*PSModulePath= WSLENV=\S+\s+$", before):   # win_powershell's own line
                    continue
                if "win_powershell" in before:                       # inside a run that win_powershell makes
                    continue
                bad.append(f"{path.relative_to(REPO)}:{n}: {line.strip()}")
    return bad


def test_every_shell_run_of_powershell_goes_through_win_powershell():
    assert not shell_offenders()
    text = (REPO / "voicemode-switch").read_text(encoding="utf-8")
    assert "win_powershell() {" in text and "win_powershell -NoProfile" in text   # the scan has something to see
