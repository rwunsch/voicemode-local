"""vml_supervisor.output (one raw output file per service start) and .devices (card, processor or
unknown, from that file or /health). The whisper lines are from a real run on an RTX 4080 Laptop
GPU, driver 596.58 (FELIX-voice, 2026-12-03, n=1 per mode)."""
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from vml_supervisor import devices, output

REPO = Path(__file__).resolve().parent.parent
CARD = ("ggml_cuda_init: found 1 CUDA devices (Total VRAM: 12281 MiB):\n"
        "whisper_backend_init_gpu: device 0: CUDA0 (type: 1)\n"
        "whisper_backend_init_gpu: found GPU device 0: CUDA0 (type: 1, cnt: 0)\n"
        "whisper_backend_init_gpu: using CUDA0 backend\n"
        "whisper_init_state: kv self size  =    6.29 MB\n")
PROCESSOR = ("ggml_cuda_init: found 1 CUDA devices (Total VRAM: 12281 MiB):\n"
             "load_backend: loaded CUDA backend from C:\\x\\ggml-cuda.dll\n"
             "whisper_backend_init_gpu: no GPU found\n")


def wrote(tmp_path, text):
    path = tmp_path / "stt.log"
    path.write_bytes(text.encode())
    return path


@pytest.mark.parametrize("text,device,backend", [
    (CARD, "card", "CUDA0"),
    (CARD.replace("\n", "\r\n"), "card", "CUDA0"),
    (PROCESSOR, "processor", None),
    ("", "unknown", None),
    ("ggml_cuda_init: found 1 CUDA devices\n", "unknown", None),               # no backend line
    ("whisper_backend_init_gpu: found GPU device 0: CUDA0\n", "unknown", None),  # found, not yet used
    ("whisper_backend_init_gpu: failed to initialize CUDA0 backend\n", "unknown", None),  # never measured
    ("whisper_backend_init_gpu: using CUDA0 backend", "unknown", None),         # still being written
    ("my text: whisper_backend_init_gpu: using CUDA0 backend\n", "unknown", None),  # not its own line
    (CARD + "whisper_backend_init_gpu: failed to initialize CUDA0 backend\n", "unknown", None),  # said before it tried
    (CARD + PROCESSOR, "unknown", None),                                        # two answers: no guess
])
def test_whisper_device_says_only_what_the_program_said(tmp_path, text, device, backend):
    found = devices.whisper_device(wrote(tmp_path, text))
    assert (found.device, found.name) == (device, backend)


def test_whisper_device_keeps_the_line_and_a_missing_file_is_unknown(tmp_path):
    assert devices.whisper_device(wrote(tmp_path, CARD)).detail == "whisper_backend_init_gpu: using CUDA0 backend"
    assert "no GPU found" in devices.whisper_device(wrote(tmp_path, PROCESSOR)).detail
    assert devices.whisper_device(tmp_path / "gone.log").device == "unknown"
    assert devices.whisper_device(None).device == "unknown"


def test_a_record_from_before_this_version_is_unknown(tmp_path):
    """Its log is the old shared run/stt.log, which can open with another start's line."""
    old = wrote(tmp_path, CARD)
    assert devices.whisper_service_device({"log": str(old)}).device == "unknown"
    new = output.fresh(tmp_path, "stt")
    new.write_text(CARD)
    assert devices.whisper_service_device({"log": str(new)}).device == "card"
    assert devices.whisper_service_device({}).device == "unknown"


def test_the_start_is_read_however_much_is_written_later(tmp_path):
    assert devices.whisper_device(wrote(tmp_path, CARD + "x" * 100 + "\n" + "later\n" * 200000)).device == "card"


@pytest.mark.parametrize("body,device", [
    ({"provider": "CUDAExecutionProvider", "provider_requested": "auto", "fallback_reason": None}, "card"),
    ({"provider": "DmlExecutionProvider"}, "card"),
    ({"provider": "CPUExecutionProvider", "provider_requested": "auto", "fallback_reason": "no CUDA libs"}, "processor"),
    ({"provider": None}, "unknown"),
    ({"provider": "SomethingExecutionProvider"}, "unknown"),
    ({"status": "ok"}, "unknown"),
    (["CUDAExecutionProvider"], "unknown"),
])
def test_speech_device_is_the_servers_own_health_answer(body, device):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps(body).encode()
            self.send_response(200 if self.path == "/health" else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        found = devices.speech_device(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
    assert found.device == device
    if isinstance(body, dict) and body.get("fallback_reason"):
        assert "no CUDA libs" in found.detail


def test_speech_device_is_unknown_when_nobody_answers():
    assert devices.speech_device(1).device == "unknown"


def test_each_start_gets_its_own_empty_file_and_the_last_few_are_kept(tmp_path):
    (tmp_path / "output").mkdir()
    foreign = [tmp_path / "output" / n for n in ("tts-notes.txt", "stt-20260101-000000-000000.log")]
    for path in foreign:
        path.write_text("keep")
    made = []
    for n in range(6):
        path = output.fresh(tmp_path, "tts")
        assert path.read_bytes() == b"" and path.parent == tmp_path / "output"
        path.write_text(str(n))
        made.append(path)
    assert len(set(made)) == 6
    assert [p.exists() for p in made] == [False] * (6 - output.KEEP) + [True] * output.KEEP
    assert all(p.exists() for p in foreign)      # other kinds and other files are left alone


def test_starts_that_wrote_nothing_do_not_push_out_a_crash(tmp_path):
    crash = output.fresh(tmp_path, "tts")
    crash.write_text("traceback")
    for _ in range(5):
        output.fresh(tmp_path, "tts")     # failed launches: empty
    assert crash.read_text() == "traceback"


def test_the_names_are_utc_so_summer_time_cannot_reorder_them(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    seen = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            seen.append(tz)
            return datetime.now(tz)

    monkeypatch.setattr(output, "datetime", Clock)
    output.fresh(tmp_path, "tts")
    assert seen == [timezone.utc]


def test_a_file_that_cannot_be_deleted_does_not_stop_the_start(tmp_path, monkeypatch):
    for _ in range(output.KEEP):
        output.fresh(tmp_path, "tts")

    def held(self, *a, **k):
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "unlink", held)
    assert output.fresh(tmp_path, "tts").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_files_are_the_users_only(tmp_path):
    assert output.fresh(tmp_path, "stt").stat().st_mode & 0o077 == 0


def test_a_new_whisper_pin_needs_the_real_check_again():
    """The reader's two lines were seen from these exact builds. When a pin changes, run
    tests/test_voicemode_native_windows.py on a Windows machine with an NVIDIA card
    (-k "gpu_check"), then record the new hashes in devices.WHISPER_LINES_CHECKED."""
    pins = json.loads((REPO / "scripts/windows/dependencies.json").read_text(encoding="utf-8"))
    for name in ("whisper", "whisper_cuda"):
        assert devices.WHISPER_LINES_CHECKED.get(name) == pins[name]["sha256"], (
            f"{name} changed: re-run the real check (see this test's docstring)")
