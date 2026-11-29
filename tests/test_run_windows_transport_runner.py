"""tests/run_windows_transport_tests.sh, run on Linux with stand-ins for powershell.exe and
wslpath: does it stage every file the Windows tests need?

B2 (9.2.0 port) added provider_discovery.py, voice_profiles.py and heard.py to
test_apply_windows.py's SOURCES and to the manifests, but the runner kept its own list of
sources, so its Linux-side apply.py stopped on a missing target before Windows ran at all.
The runner now reads SOURCES itself; these tests hold it to that.
"""
import ast
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUNNER = REPO / "tests" / "run_windows_transport_tests.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _sources() -> dict:
    tree = ast.parse((REPO / "tests" / "test_apply_windows.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "SOURCES" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("no SOURCES in test_apply_windows.py")


def _shim(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/bash\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)


@pytest.fixture(params=["VM_SRC", "VM812_SRC"])
def staged(tmp_path, request):
    # VM812_SRC is the old name of VM_SRC; the runner accepts either.
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources, now 9.2.0)")
    bindir, wintemp, log = tmp_path / "bin", tmp_path / "wintemp", tmp_path / "log"
    bindir.mkdir(), wintemp.mkdir(), log.mkdir()
    # GetTempPath answers the fake temp dir; the pytest run records the staged tree and its
    # command line instead of running anything (the runner deletes the tree on exit).
    _shim(bindir, "powershell.exe",
          'case "$*" in *GetTempPath*) echo "' + str(wintemp) + '/"; exit 0;; esac\n'
          'printf "%s" "$*" > "' + str(log / "command") + '"\n'
          'd=$(ls -d "' + str(wintemp) + '"/vml-transport-tests-* | head -1)\n'
          'cp -r "$d" "' + str(log / "tree") + '"\n'
          'exit 0\n')
    _shim(bindir, "wslpath", 'echo "$2"\n')
    env = {k: v for k, v in os.environ.items() if k not in ("VM_SRC", "VM812_SRC")}
    env.update({"PATH": f"{bindir}:{os.environ['PATH']}", request.param: raw})
    r = subprocess.run(["bash", str(RUNNER)], capture_output=True, text=True, env=env, timeout=300)
    return r, log


def test_the_runner_stages_every_source_and_its_linux_apply_succeeds(staged):
    r, log = staged
    assert r.returncode == 0, r.stdout + r.stderr
    tree = log / "tree"
    for rel, name in _sources().items():
        assert (tree / "vm812" / name).is_file(), name
        assert (tree / "expected" / "voice_mode" / rel).is_file(), rel
    # B2's three: patched by Linux's apply.py, so the expected tree differs from pristine
    for name in ("heard.py", "provider_discovery.py", "voice_profiles.py"):
        assert (tree / "expected" / "voice_mode" / name).read_bytes() != (tree / "vm812" / name).read_bytes(), name


def test_the_runner_also_runs_the_heard_tests_on_windows_with_the_sources(staged):
    # heard.py without fcntl (B2) is simulated on Linux; on Windows the same tests meet the
    # real msvcrt. They read VM_SRC/heard.py, so the runner passes the staged folder.
    r, log = staged
    assert r.returncode == 0, r.stdout + r.stderr
    command = (log / "command").read_text()
    assert "test_heard_text_switch_patch.py" in command
    assert "$env:VM_SRC=" in command
    assert (log / "tree" / "tests" / "test_heard_text_switch_patch.py").is_file()


def test_sources_cover_every_file_the_default_manifest_touches():
    # test_apply_windows.py applies manifest.json to a tree made of SOURCES only.
    manifest = json.loads((REPO / "patches" / "manifest.json").read_text(encoding="utf-8"))
    touched = set(manifest["unshare"])
    for step in manifest["steps"]:
        touched.update(step.get("targets", []))
    assert touched <= set(_sources()), sorted(touched - set(_sources()))
