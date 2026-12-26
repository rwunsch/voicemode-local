"""patches/dictation_windows.py's paste on the real Windows clipboard (Task 8b, ruling R-PASTE).

Runs only on Windows (tests/run_windows_transport_tests.sh). It uses the paste's own steps,
Keyboard.take (save the clipboard, put the text and the three markers) and Keyboard.give_back
(put the saved formats back while nothing new was copied), on the real clipboard.

SAFETY: no key is pressed: no Ctrl+V and no SendInput at all (the real send is replaced by a
failure), so nothing is pasted into any program. The clipboard is touched: whatever it held
before the test is saved by the fixture and put back at the end (formats that cannot be saved,
such as a GDI bitmap handle, are lost; Windows keeps a bitmap's CF_DIB, which is saved). The
texts used are test sentinels, never dictated words.
"""
import sys
import time
import uuid
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation_windows as dw  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the real Windows clipboard")

CF_UNICODETEXT = 13
EXCLUDE, HISTORY, CLOUD = ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                           "CanUploadToCloudClipboard")


def _open(api):
    for _ in range(100):   # another program may hold it for a moment
        if api.open_clipboard(None):
            return
        time.sleep(0.02)
    pytest.fail("the clipboard stayed busy for 2 s")


def _read_all(api) -> dict:
    """{format: bytes or None} of what the clipboard holds now."""
    _open(api)
    try:
        return {fmt: api.read_format(fmt) for fmt in api.clipboard_formats()}
    finally:
        api.close_clipboard()


def _put_text(api, text) -> None:
    """A test text, with the three markers so it stays out of the tester's clipboard history
    and cloud clipboard (review M5)."""
    _open(api)
    try:
        assert api.empty_clipboard()
        assert api.write_format(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))
        for name, data in dw.MARKERS:
            assert api.write_format(api.register_format(name), data)
    finally:
        api.close_clipboard()


def test_real_record_whether_close_changes_the_sequence_number(kb, capsys):
    """Review M3, parked: take() reads the sequence number after CloseClipboard. Whether closing
    changes it is recorded here (printed, run with -s or see -rP), never failed on."""
    _keyboard, api = kb
    _open(api)
    try:
        assert api.empty_clipboard()
        assert api.write_format(CF_UNICODETEXT, f"vml-seq-{uuid.uuid4().hex}\0".encode("utf-16-le"))
        for name, data in dw.MARKERS:
            assert api.write_format(api.register_format(name), data)
        before = api.clipboard_sequence()
    finally:
        api.close_clipboard()
    after = api.clipboard_sequence()
    with capsys.disabled():
        print(f"\n[M3] clipboard sequence before CloseClipboard {before}, after {after}: "
              f"{'changed' if after != before else 'unchanged'}")


def _text(data) -> str:
    """CF_UNICODETEXT bytes as text, up to the first NUL (GlobalSize may round the block up)."""
    assert data is not None
    return data[: len(data) // 2 * 2].decode("utf-16-le").split("\0", 1)[0]


@pytest.fixture
def kb(monkeypatch):
    """A pasting Keyboard on the real clipboard that can never press a key; the machine's own
    clipboard saved first and put back afterwards."""
    api = dw._api()

    def no_keys(*args, **kwargs):
        raise AssertionError("the clipboard test sent input")
    monkeypatch.setattr(dw._Win32, "send", no_keys)
    keyboard = dw.Keyboard(api)
    machine, _lost, _ours = keyboard.take("voicemode-local clipboard test")
    try:
        yield keyboard, api
    finally:
        keyboard.give_back(machine, api.clipboard_sequence())


def test_real_take_puts_the_text_and_the_markers_and_give_back_restores(kb):
    keyboard, api = kb
    previous = f"vml-previous-{uuid.uuid4().hex}"
    sentinel = f"vml-sentinel-äöü-😀-{uuid.uuid4().hex}"
    _put_text(api, previous)

    saved, lost, ours = keyboard.take(sentinel)
    assert lost == 0                                   # plain text: everything can be saved
    assert any(fmt == CF_UNICODETEXT for fmt, _ in saved)
    now = _read_all(api)
    assert _text(now[CF_UNICODETEXT]) == sentinel
    ids = {name: api.register_format(name) for name in (EXCLUDE, HISTORY, CLOUD)}
    assert all(ids.values())
    assert ids[EXCLUDE] in now
    assert now[ids[HISTORY]][:4] == b"\0\0\0\0"          # DWORD 0
    assert now[ids[CLOUD]][:4] == b"\0\0\0\0"            # DWORD 0
    assert api.clipboard_sequence() == ours            # reading changes nothing

    assert keyboard.give_back(saved, ours) == "yes"
    after = _read_all(api)
    assert _text(after[CF_UNICODETEXT]) == previous
    assert sentinel not in _text(after[CF_UNICODETEXT])


def test_real_give_back_leaves_a_new_copy_alone(kb):
    keyboard, api = kb
    _put_text(api, f"vml-previous-{uuid.uuid4().hex}")
    saved, _lost, ours = keyboard.take(f"vml-sentinel-{uuid.uuid4().hex}")
    theirs = f"vml-theirs-{uuid.uuid4().hex}"
    _put_text(api, theirs)                             # as if the user copied something meanwhile
    assert api.clipboard_sequence() != ours
    assert keyboard.give_back(saved, ours) == "changed"
    assert _text(_read_all(api)[CF_UNICODETEXT]) == theirs


def test_real_an_empty_clipboard_comes_back_empty(kb):
    keyboard, api = kb
    _open(api)
    try:
        assert api.empty_clipboard()
    finally:
        api.close_clipboard()
    saved, lost, ours = keyboard.take(f"vml-sentinel-{uuid.uuid4().hex}")
    assert saved == [] and lost == 0
    assert keyboard.give_back(saved, ours) == "yes"
    assert _read_all(api) == {}
