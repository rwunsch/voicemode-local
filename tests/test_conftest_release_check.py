"""tests/conftest.py: a test skipped for want of VM_SRC fails under a release check, and
VM812_SRC (its name until the 9.2.0 port) is still accepted.

Runs pytest in a subprocess on a scratch folder holding a copy of conftest.py and one
test that skips the way the patch tests do, so the hook is seen from outside.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

CONFTEST = Path(__file__).resolve().parent / "conftest.py"

SKIPPING_TEST = '''
import os, pytest

def test_needs_sources():
    if not os.environ.get("VM_SRC"):
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")

def test_other_skip():
    pytest.skip("needs Windows")
'''


def _run(tmp_path, **env):
    shutil.copy(CONFTEST, tmp_path / "conftest.py")
    (tmp_path / "test_sample.py").write_text(SKIPPING_TEST, encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if k not in ("VM_SRC", "VM812_SRC", "VM_HISTORY_SRC", "VOICEMODE_RELEASE_CHECK")}
    clean.update(env)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           f"--rootdir={tmp_path}", str(tmp_path)],
                          capture_output=True, text=True, env=clean, cwd=tmp_path)


def test_release_check_fails_when_vm_src_missing(tmp_path):
    result = _run(tmp_path, VOICEMODE_RELEASE_CHECK="1")
    assert result.returncode != 0, result.stdout
    assert "VOICEMODE_RELEASE_CHECK=1 but VM_SRC is not set" in result.stdout
    assert "1 failed" in result.stdout and "1 skipped" in result.stdout, result.stdout


def test_without_release_check_skips_with_a_loud_warning(tmp_path):
    result = _run(tmp_path)
    assert result.returncode == 0, result.stdout
    assert "2 skipped" in result.stdout
    assert "WARNING: 1 test(s) skipped because VM_SRC is not set" in result.stdout


def test_no_warning_when_nothing_needed_it(tmp_path):
    result = _run(tmp_path, VM_SRC=str(tmp_path))
    assert result.returncode == 0, result.stdout
    assert "VM_SRC is not set" not in result.stdout


def test_the_old_name_vm812_src_is_still_accepted(tmp_path):
    result = _run(tmp_path, VM812_SRC=str(tmp_path), VOICEMODE_RELEASE_CHECK="1")
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout and "1 skipped" in result.stdout, result.stdout


HISTORY_TEST = '''
import os, pytest

def test_needs_history():
    if not os.environ.get("VM_HISTORY_SRC"):
        pytest.skip("VM_HISTORY_SRC not set (dir holding pristine voice-mode 8.12.0 sources)")
'''


def test_the_frozen_history_sources_are_enforced_too(tmp_path):
    (tmp_path / "test_history.py").write_text(HISTORY_TEST, encoding="utf-8")
    result = _run(tmp_path, VM_SRC=str(tmp_path), VOICEMODE_RELEASE_CHECK="1")
    assert result.returncode != 0, result.stdout
    assert "VOICEMODE_RELEASE_CHECK=1 but VM_HISTORY_SRC is not set" in result.stdout
