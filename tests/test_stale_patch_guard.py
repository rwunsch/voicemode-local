"""apply.py refuses to leave a stale patch set in place (found 2026-11-29 on the Mac update).

Each patch script is idempotent by marker: a file that already carries its marker is left alone.
So re-running apply.py on a voice_mode that an OLDER voicemode-local patched kept the old patch
text for every patch whose text changed, and said "Done". install-mac.sh skips the reinstall
when voice-mode 8.12.0 is present, and Windows native's `uv pip sync` only reinstalls a changed
version, so both update paths shipped the old code silently.

Now apply.py writes a stamp of the patch set beside the package (outside voice_mode/, so the
byte-identical baseline comparison is untouched). A package that carries voicemode-local
patches from a different or unknown patch set is refused with the reinstall command; a pristine
package, or one patched by this same set, applies as before.
"""
import importlib.util
import io
import json
from pathlib import Path

PATCHES = Path(__file__).resolve().parent.parent / "patches"
spec = importlib.util.spec_from_file_location("apply_py", PATCHES / "apply.py")
apply_py = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apply_py)


def _manifest(module="ptt_core.py"):
    return {"unshare": [], "steps": [{"copy": module, "to": module}]}


def _pkg(tmp_path):
    pkg = tmp_path / "site-packages" / "voice_mode"
    pkg.mkdir(parents=True)
    (pkg / "core.py").write_text("x = 1\n")
    return pkg


def test_a_pristine_package_is_patched_and_stamped(tmp_path):
    pkg = _pkg(tmp_path)
    out = io.StringIO()
    assert apply_py.run(pkg, _manifest(), out=out) == 0, out.getvalue()
    stamp = json.loads((pkg.parent / apply_py.STAMP_NAME).read_text(encoding="utf-8"))
    assert stamp["patch_set"] == apply_py.patch_set_id(_manifest())
    assert not (pkg / apply_py.STAMP_NAME).exists()      # never inside voice_mode/


def test_the_same_patch_set_applies_again(tmp_path):
    pkg = _pkg(tmp_path)
    assert apply_py.run(pkg, _manifest(), out=io.StringIO()) == 0
    out = io.StringIO()
    assert apply_py.run(pkg, _manifest(), out=out) == 0, out.getvalue()


def test_a_package_patched_by_another_patch_set_is_refused(tmp_path):
    pkg = _pkg(tmp_path)
    assert apply_py.run(pkg, _manifest("ptt_core.py"), out=io.StringIO()) == 0
    (pkg / "core.py").write_text("x = 1  # voicemode-local old patch\n")
    before = (pkg / "core.py").read_bytes()
    out = io.StringIO()
    rc = apply_py.run(pkg, _manifest("voice_pill_state.py"), out=out)
    assert rc == apply_py.STALE_EXIT
    assert "reinstall" in out.getvalue().lower() and "voice-mode==" in out.getvalue()
    assert (pkg / "core.py").read_bytes() == before            # nothing touched
    assert not (pkg / "voice_pill_state.py").exists()


def test_patches_without_a_stamp_are_refused(tmp_path):
    """A voice_mode patched before stamps existed: which patch set is unknown."""
    pkg = _pkg(tmp_path)
    (pkg / "core.py").write_text("x = 1  # voicemode-local something\n")
    out = io.StringIO()
    assert apply_py.run(pkg, _manifest(), out=out) == apply_py.STALE_EXIT
    assert "reinstall" in out.getvalue().lower()


def test_the_patch_set_id_changes_when_any_listed_file_changes(tmp_path, monkeypatch):
    a = apply_py.patch_set_id(_manifest())
    other = tmp_path / "patches"
    other.mkdir()
    (other / "ptt_core.py").write_bytes((PATCHES / "ptt_core.py").read_bytes() + b"\n# changed\n")
    assert apply_py.patch_set_id(_manifest(), patches=other) != a
    assert apply_py.patch_set_id(_manifest()) == a
