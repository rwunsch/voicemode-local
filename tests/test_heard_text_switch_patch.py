"""patches/patch_heard_text_switch.py on pristine voice-mode 9.2.0 heard.py (VM812_SRC/heard.py).

Two changes to upstream's heard log ($VOICEMODE_BASE_DIR/logs/conversations/heard_*.jsonl):
- VOICEMODE_SAVE_CONVERSATION_TEXT=false (also 0, no, off) makes heard.append write nothing
  and return a record-shaped dict (seq 0), so its callers carry on; read at call time;
  default true = upstream's behaviour.
- heard.py imports and works without fcntl (native Windows): msvcrt locking, else no lock.
heard.py stays standard-library only: the ride-along hook runs it as a script.
"""
import importlib.util
import json
import os
import subprocess
import sys
import types
import uuid
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
SCRIPT = PATCHES / "patch_heard_text_switch.py"
MARKER = "VML: SAVE CONVERSATION TEXT"
SETTING = "VOICEMODE_SAVE_CONVERSATION_TEXT"


def _src() -> Path:
    raw = os.environ.get("VM812_SRC")
    if not raw:
        pytest.skip("VM812_SRC not set (dir holding pristine 9.2.0 sources)")
    path = Path(raw) / "heard.py"
    if not path.is_file():
        pytest.skip(f"{path} missing: heard.py is new in voice-mode 9.x")
    return path


def _run(target):
    return subprocess.run([sys.executable, str(SCRIPT), str(target)], capture_output=True, text=True)


@pytest.fixture
def pristine(tmp_path):
    d = tmp_path / "pristine"
    d.mkdir()
    (d / "heard.py").write_bytes(_src().read_bytes())
    return d / "heard.py"


@pytest.fixture
def patched(tmp_path):
    d = tmp_path / "patched"
    d.mkdir()
    target = d / "heard.py"
    target.write_bytes(_src().read_bytes())
    r = _run(target)
    assert r.returncode == 0, r.stdout + r.stderr
    return target


def _load(path: Path):
    name = "vml_heard_" + uuid.uuid4().hex[:8]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lines(directory: Path):
    return [json.loads(l) for f in sorted(directory.glob("heard_*.jsonl"))
            for l in f.read_text(encoding="utf-8").splitlines()]


# --- the switch ---------------------------------------------------------------

@pytest.mark.parametrize("off", ["false", "0", "no", "off", "FALSE", " Off "])
def test_off_writes_nothing_and_the_caller_gets_a_record(patched, tmp_path, monkeypatch, off):
    heard = _load(patched)
    logs = tmp_path / "logs"
    monkeypatch.setenv(SETTING, off)   # set after import: read at call time
    rec = heard.turn("hello there", via="converse", directory=logs)
    assert not logs.exists()
    assert rec["kind"] == "turn" and rec["text"] == "hello there" and rec["final"] is True
    assert rec["seq"] == 0 and rec["via"] == "converse" and "ts" in rec and rec["v"] == heard.SCHEMA
    # Every kind a caller uses, including the ones listen's Sink turns into int(rec["seq"]).
    assert int(heard.event("listen-started", directory=logs)["seq"]) == 0
    assert heard.saying("hi", utt="u1", directory=logs)["final"] is False
    assert heard.said(utt="u1", directory=logs)["kind"] == "said"
    assert not logs.exists()


def test_off_still_refuses_a_bad_record(patched, tmp_path, monkeypatch):
    """Callers see the same errors either way, so a bug does not hide behind the switch."""
    heard = _load(patched)
    monkeypatch.setenv(SETTING, "false")
    with pytest.raises(ValueError):
        heard.append("nonsense", text="x", directory=tmp_path / "logs")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="pristine heard.py imports fcntl, which Windows lacks: the reason for this patch")
@pytest.mark.parametrize("on", [None, "true", "1", "yes", "on", ""])
def test_on_writes_as_upstream(pristine, patched, tmp_path, monkeypatch, on):
    if on is None:
        monkeypatch.delenv(SETTING, raising=False)
    else:
        monkeypatch.setenv(SETTING, on)
    old, new = _load(pristine), _load(patched)
    a, b = tmp_path / "a", tmp_path / "b"
    for heard, logs in ((old, a), (new, b)):
        heard.turn("first", via="converse", directory=logs)
        heard.saying("second", utt="u1", directory=logs)
        heard.said(utt="u1", directory=logs)
    strip = lambda recs: [{k: v for k, v in r.items() if k != "ts"} for r in recs]
    assert strip(_lines(b)) == strip(_lines(a)) and len(_lines(b)) == 3
    assert [r["seq"] for r in _lines(b)] == [1, 2, 3]


def test_switching_back_on_continues_the_count(patched, tmp_path, monkeypatch):
    heard = _load(patched)
    logs = tmp_path / "logs"
    heard.turn("one", directory=logs)
    monkeypatch.setenv(SETTING, "off")
    heard.turn("not kept", directory=logs)
    monkeypatch.setenv(SETTING, "true")
    heard.turn("two", directory=logs)
    assert [(r["seq"], r["text"]) for r in _lines(logs)] == [(1, "one"), (2, "two")]


# --- without fcntl (native Windows) ------------------------------------------------

def _without_fcntl(code: str, patched: Path, tmp_path: Path, fake_msvcrt: bool):
    """Run code in a fresh interpreter where `import fcntl` fails, as on Windows."""
    prelude = (
        "import sys, types, importlib.util\n"
        "sys.modules['fcntl'] = None\n"
        "calls = []\n"
    )
    if fake_msvcrt:
        prelude += (
            "m = types.ModuleType('msvcrt')\n"
            "m.LK_NBLCK, m.LK_UNLCK = 2, 0\n"
            "m.locking = lambda fd, mode, n: calls.append((mode, n))\n"
            "sys.modules['msvcrt'] = m\n"
        )
    else:
        prelude += "sys.modules['msvcrt'] = None\n"
    prelude += (
        f"spec = importlib.util.spec_from_file_location('heard_nofcntl', {str(patched)!r})\n"
        "heard = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(heard)\n"
    )
    env = {k: v for k, v in os.environ.items() if k != SETTING}
    return subprocess.run([sys.executable, "-c", prelude + code], capture_output=True, text=True,
                          env=env, cwd=str(tmp_path))


def test_pristine_needs_fcntl(pristine, tmp_path):
    """Documents the reason for the second change: upstream's import fails without fcntl."""
    r = _without_fcntl("", pristine, tmp_path, fake_msvcrt=False)
    assert r.returncode != 0 and "fcntl" in r.stderr


def test_without_fcntl_msvcrt_locks_and_unlocks(patched, tmp_path):
    logs = tmp_path / "logs"
    code = (
        f"rec = heard.turn('hello', directory=__import__('pathlib').Path({str(logs)!r}))\n"
        "with heard._SessionLock('s1', 1.0, directory=__import__('pathlib').Path("
        f"{str(tmp_path / 'cursors')!r})) as got:\n"
        "    assert got\n"
        "print(rec['seq'], calls)\n"
    )
    r = _without_fcntl(code, patched, tmp_path, fake_msvcrt=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1 [(2, 1), (0, 1), (2, 1), (0, 1)]"
    assert [x["text"] for x in _lines(logs)] == ["hello"]


def test_without_fcntl_or_msvcrt_it_still_writes(patched, tmp_path):
    logs = tmp_path / "logs"
    code = (f"print(heard.turn('hello', directory=__import__('pathlib').Path({str(logs)!r}))['seq'])\n")
    r = _without_fcntl(code, patched, tmp_path, fake_msvcrt=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1" and [x["text"] for x in _lines(logs)] == ["hello"]


def test_session_lock_busy_is_reported_as_busy_with_msvcrt(patched, tmp_path):
    """msvcrt raises EACCES/EDEADLOCK for a held lock; _SessionLock must treat it as busy."""
    code = (
        "import errno\n"
        "def busy(fd, mode, n):\n"
        "    if mode == 2: raise OSError(36, 'Resource deadlock avoided')\n"
        "sys.modules['msvcrt'].locking = busy\n"
        "with heard._SessionLock('s1', 0.05, directory=__import__('pathlib').Path("
        f"{str(tmp_path / 'cursors')!r})) as got:\n"
        "    print(got)\n"
    )
    r = _without_fcntl(code, patched, tmp_path, fake_msvcrt=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "False"


def test_patched_heard_imports_only_the_standard_library(patched):
    """At module level, which the hook pays for. (Upstream's input_device_name imports
    sounddevice lazily inside the function, on purpose; that is not ours to judge.)"""
    import ast
    tree = ast.parse(patched.read_text(encoding="utf-8"))
    top = []
    for node in tree.body:
        top.append(node)
        if isinstance(node, ast.Try):
            top += node.body + [s for h in node.handlers for s in h.body] + node.orelse
    names = set()
    for node in top:
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports: heard.py runs as a script"
            names.add(node.module.split(".")[0])
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    assert names <= stdlib, names - stdlib


# --- the patch script ------------------------------------------------------------

def test_idempotent(patched):
    once = patched.read_bytes()
    r = _run(patched)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert patched.read_bytes() == once


def test_drift_fails_loudly_and_writes_nothing(pristine):
    text = pristine.read_text(encoding="utf-8").replace("import fcntl\n", "import fcntl as _f\n")
    pristine.write_text(text, encoding="utf-8")
    r = _run(pristine)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert pristine.read_text(encoding="utf-8") == text


def test_crlf_is_kept(pristine):
    pristine.write_bytes(pristine.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(pristine).returncode == 0
    data = pristine.read_bytes()
    assert MARKER.encode() in data and b"\n" not in data.replace(b"\r\n", b"")


def test_refuses_other_files(tmp_path):
    other = tmp_path / "converse.py"
    other.write_text("x = 1\n")
    assert _run(other).returncode == 2
