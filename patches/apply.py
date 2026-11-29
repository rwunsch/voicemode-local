#!/usr/bin/env python3
"""Apply voicemode-local's patches to an installed voice_mode package.

What runs, and in which order, is patches/manifest.json:

  unshare  files given a private copy first when they are hard links
  steps    in order: {"patch": script, "targets": [...]} runs
           `python <script> <voice_mode>/<target>` once per target;
           {"copy": module, "to": path} installs a module into the package.

It replaces the logic that lived in apply.sh, which now only calls this, and was
checked to give byte-identical files (tests/test_apply_py.py). Needs only the
standard library, so it runs under any Python that can run voice-mode, on Linux,
macOS and native Windows.

Stops at the first failure, with that script's exit code, before anything later
in the list runs: a copied module must never arrive without the patch that
expects it, or the other way round. A file the manifest lists but that does not
exist is an error, not a skip.

Usage:
  apply.py [venv-path]               venv-path defaults to the .venv beside patches/
  apply.py --package-dir <voice_mode-dir>
  add --native-windows for native Windows' list (manifest.windows.json), which has no ffmpeg
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.json"
# Native Windows only: manifest.json plus FELIX's no-ffmpeg and early-scipy patches.
NATIVE_WINDOWS_MANIFEST = HERE / "manifest.windows.json"


def find_package(venv: Path):
    """voice_mode inside a POSIX (lib/pythonX.Y) or Windows (Lib) venv, else None."""
    for d in sorted((Path(venv) / "lib").glob("python*/site-packages/voice_mode")):
        if d.is_dir():
            return d
    win = Path(venv) / "Lib" / "site-packages" / "voice_mode"
    return win if win.is_dir() else None


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _say(out, line: str) -> None:
    print(line, file=out, flush=True)


def unshare(path: Path, out) -> None:
    """Give a hard-linked file its own copy, so patching it cannot write through.

    `uv pip install` hard-links site-packages from ~/.cache/uv, shared with the
    cache entry and every other venv built from it; patching in place once made a
    pristine venv report "already patched" (2026-09-05). Copy then rename, keeping
    mode and times, as apply.sh's `cp -p` + `mv -f` did.
    """
    if path.is_file() and os.stat(path).st_nlink > 1:
        tmp = path.with_name(path.name + ".vmltmp")
        shutil.copy2(path, tmp)
        os.replace(tmp, path)
        _say(out, f"[patches] unshared hardlink: {path}")


# The patch set a voice_mode was patched with, recorded beside the package (outside voice_mode/,
# which the byte-identical baseline test compares). Each patch is idempotent by marker, so
# re-applying a NEWER patch set over an older one silently kept the old patch text (found
# 2026-11-29: install-mac.sh and Windows native's `uv pip sync` both skip reinstalling an
# unchanged voice-mode version). A stale or unknown patch set is now refused.
STAMP_NAME = "voicemode_local_patches.json"
STALE_EXIT = 3
MARKER = "voicemode-local"
UPSTREAM_PIN = "voice-mode==8.12.0"


def patch_set_id(manifest: dict, patches: Path = HERE) -> str:
    """sha256 over the manifest and every file it lists, in manifest order."""
    h = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8"))
    for step in manifest["steps"]:
        name = step.get("patch") or step.get("copy")
        h.update(b"\0" + name.encode("utf-8") + b"\0")
        h.update((Path(patches) / name).read_bytes())
    return h.hexdigest()


def _carries_patches(pkg: Path, manifest: dict) -> bool:
    """Does a file a patch step targets already carry a voicemode-local patch? Only patch
    targets can go stale: copied modules are overwritten on every apply."""
    targets = {rel for step in manifest["steps"] if "patch" in step for rel in step["targets"]}
    for rel in sorted(targets):
        try:
            if MARKER in (pkg / rel).read_text(encoding="utf-8", errors="ignore"):
                return True
        except OSError:
            continue
    return False


def _stale(pkg: Path, current: str, manifest: dict):
    """None when pkg may be patched with `current`; else why not."""
    stamp = pkg.parent / STAMP_NAME
    try:
        recorded = json.loads(stamp.read_text(encoding="utf-8")).get("patch_set")
    except (OSError, ValueError, AttributeError):
        recorded = None
    if recorded == current:
        return None
    if not _carries_patches(pkg, manifest):
        return None          # pristine: safe to patch
    if recorded is None:
        return "it carries voicemode-local patches from an unknown (older) patch set"
    return "it carries voicemode-local patches from a different patch set"


def run(pkg: Path, manifest: dict, python: str = sys.executable, out=None,
        patches: Path = HERE) -> int:
    out = out or sys.stdout
    pkg = Path(pkg)
    for step in manifest["steps"]:
        name = step.get("patch") or step.get("copy")
        if not name or not (patches / name).is_file():
            _say(out, f"[patches] ERROR: {name!r} is listed in the manifest but not in {patches}")
            return 1
    current = patch_set_id(manifest, patches)
    why = _stale(pkg, current, manifest)
    if why:
        _say(out, f"[patches] ERROR: {pkg} was not patched: {why}, and patches already in a file "
                  "are never re-applied, so its old patch text would stay.")
        _say(out, "[patches] Reinstall pristine voice-mode, then apply again, e.g. "
                  f"uv pip install --python <venv python> --reinstall-package voice-mode \"{UPSTREAM_PIN}\"")
        return STALE_EXIT
    for rel in manifest["unshare"]:
        unshare(pkg / rel, out)
    env = dict(os.environ, PYTHONUTF8="1")
    for step in manifest["steps"]:
        if "patch" in step:
            for rel in step["targets"]:
                if out is sys.stdout:
                    sys.stdout.flush()
                r = subprocess.run([python, str(patches / step["patch"]), str(pkg / rel)],
                                   env=env, capture_output=out is not sys.stdout, text=True)
                if out is not sys.stdout:
                    out.write(r.stdout + r.stderr)
                if r.returncode != 0:
                    _say(out, f"[patches] ERROR: {step['patch']} failed on {rel} (exit {r.returncode})")
                    return r.returncode
        else:
            dest = pkg / step["to"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(patches / step["copy"], dest)
            _say(out, f"[patches] installed {step['to']}")
    (pkg.parent / STAMP_NAME).write_text(json.dumps({"patch_set": current}) + "\n", encoding="utf-8")
    _say(out, "[patches] Done. Restart Claude Code for changes to take effect.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("venv", nargs="?", default=str(HERE.parent / ".venv"))
    ap.add_argument("--package-dir", help="the voice_mode directory itself")
    ap.add_argument("--manifest", default=None, help="default: manifest.json")
    ap.add_argument("--native-windows", action="store_true",
                    help="use manifest.windows.json: native Windows, no ffmpeg")
    args = ap.parse_args(argv)
    if args.manifest and args.native_windows:
        print("[patches] ERROR: give --manifest or --native-windows, not both")
        return 1
    manifest_path = Path(args.manifest) if args.manifest else (
        NATIVE_WINDOWS_MANIFEST if args.native_windows else MANIFEST)
    if args.package_dir:
        pkg = Path(args.package_dir)
        if not pkg.is_dir():
            print(f"[patches] ERROR: {pkg} is not a directory")
            return 1
    else:
        pkg = find_package(Path(args.venv))
        if pkg is None:
            print(f"[patches] ERROR: Could not find voice_mode in {args.venv}")
            return 1
    return run(pkg, load_manifest(manifest_path))


if __name__ == "__main__":
    sys.exit(main())
