"""Frozen history: the 8.12.0 byte-identical baselines, exactly as they stood at the last
8.12.0 release (v1.2.28, 8359c41), on pristine voice-mode 8.12.0.

Everything compared comes from git, nothing from today's patches/:

- tests/test_apply_py.py at 8359c41: apply.sh at 8055781 (the last shell apply.sh) against
  apply.py at 8359c41, directly and through the delegating apply.sh, with 8359c41's INTENDED
  lists and its copied modules; and the old apply.sh kept a hard-linked file private.
- tests/test_native_manifest.py at 8359c41: manifest.json and its output at d30ec68 against
  8359c41, with 8359c41's INTENDED lists.

They keep proving that the move from shell to Python was exact, and no longer depend on
today's patches/. The live baselines are on 9.2.0 (test_apply_py.py, test_native_manifest.py).

Needs VM_HISTORY_SRC: a flat folder of pristine voice-mode 8.12.0 files, built like VM_SRC
(docs/releasing/README.md) with 8.12.0, e.g. ~/.cache/voicemode-local/vm812/flat.
"""
import importlib.util
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FROZEN = "8359c41"   # v1.2.28, the last 8.12.0 release
VERSION = "8.12.0"


def _history_src() -> Path:
    raw = os.environ.get("VM_HISTORY_SRC")
    if not raw:
        pytest.skip("VM_HISTORY_SRC not set (dir holding pristine voice-mode 8.12.0 sources)")
    src = Path(raw)
    version = src / "__version__.py"
    if not version.is_file() or f'__version__ = "{VERSION}"' not in version.read_text(encoding="utf-8"):
        pytest.fail(f"VM_HISTORY_SRC={src} is not pristine voice-mode {VERSION} (no matching __version__.py)")
    return src


@pytest.fixture(scope="module")
def frozen_tree(tmp_path_factory):
    src = _history_src()
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout: the frozen baselines cannot be read")
    root = tmp_path_factory.mktemp("frozen")
    r = subprocess.run(["git", "-C", str(REPO), "archive", FROZEN, "patches", "tests", "ui/pill",
                        "pill-windows.ps1"], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(root, filter="data")
    return root, src


def _load(root: Path, name: str, src: Path):
    """The test module as it was at FROZEN. Its PATCHES is that commit's patches/; REPO is
    pointed back here only for its git reads of older commits; its sources are 8.12.0."""
    saved_path, saved_apply = list(sys.path), sys.modules.get("apply")
    try:
        spec = importlib.util.spec_from_file_location(f"_frozen_{name}", root / "tests" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = saved_path
        if saved_apply is None:
            sys.modules.pop("apply", None)
        else:
            sys.modules["apply"] = saved_apply
    assert mod.PATCHES == root / "patches"
    mod.REPO = REPO
    mod._src = lambda: src
    return mod


def _fixture_body(fixture):
    """The undecorated function of a pytest fixture (pytest refuses direct calls)."""
    for get in (lambda f: f._get_wrapped_function(), lambda f: f.__pytest_wrapped__.obj,
                lambda f: f.__wrapped__):
        try:
            return get(fixture)
        except AttributeError:
            continue
    raise AssertionError("cannot reach the frozen fixture's function on this pytest")


class _Factory:
    def __init__(self, base: Path):
        self.base = base

    def mktemp(self, name: str) -> Path:
        path = self.base / name
        path.mkdir(parents=True)
        return path


@pytest.fixture(scope="module")
def frozen_apply(frozen_tree, tmp_path_factory):
    root, src = frozen_tree
    old = _load(root, "test_apply_py", src)
    baseline = _fixture_body(old.baseline)(_Factory(tmp_path_factory.mktemp("frozen_baseline")))
    return old, baseline


def test_frozen_apply_py_is_byte_identical_to_the_shell_apply_sh(frozen_apply, tmp_path):
    old, baseline = frozen_apply
    old.test_apply_py_is_byte_identical_to_the_baseline_apply_sh(baseline, tmp_path)


def test_frozen_delegating_apply_sh_is_byte_identical_to_the_shell_apply_sh(frozen_apply, tmp_path):
    old, baseline = frozen_apply
    old.test_delegating_apply_sh_is_byte_identical_to_the_baseline(baseline, tmp_path)


def test_frozen_shell_apply_sh_kept_a_hard_link_private(frozen_apply, tmp_path):
    old, baseline = frozen_apply
    old.test_hardlinks_are_broken_before_patching(baseline, tmp_path)


def test_frozen_default_manifest_file_is_unchanged_since_d30ec68(frozen_tree):
    root, src = frozen_tree
    _load(root, "test_native_manifest", src).test_default_manifest_file_is_unchanged()


def test_frozen_default_output_is_byte_identical_to_d30ec68(frozen_tree, tmp_path):
    root, src = frozen_tree
    _load(root, "test_native_manifest", src).test_default_output_is_byte_identical_to_before(tmp_path)
