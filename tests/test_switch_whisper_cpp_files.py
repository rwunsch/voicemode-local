"""whisper.cpp's server writes request audio into its current directory (`--convert`), and
leaves it there if ffmpeg fails. `voicemode-switch` must start it in a private folder, never in
the folder the caller (a chat's project) happens to be in."""
import os
import stat
import subprocess

from test_switch_port_identity import SWITCH, Box, _stub

CONFIG = "STT_ENGINE=whisper-cpp\nWHISPER_CPP_MODEL={model}\n"
URLS = "VOICEMODE_STT_BASE_URLS=http://127.0.0.1:2022/v1\n"


def _box(tmp_path, model):
    box = Box(tmp_path, CONFIG.format(model=model), URLS)
    box.started = box.scratch / "started.txt"
    _stub(box.bin / "whisper-server", f'{{ pwd; printf "%s\\n" "$@"; }} > "{box.started}"')
    return box


def _ensure_from(box, cwd):
    env = {**os.environ, "HOME": str(box.home), "PATH": f"{box.bin}:{os.environ['PATH']}"}
    subprocess.run([str(box.script), "ensure"], cwd=cwd, env=env, capture_output=True, text=True,
                   timeout=30)
    return box.wait_for(box.started).splitlines()


def test_it_starts_in_a_private_folder_not_the_callers(tmp_path):
    box = _box(tmp_path, "/models/ggml-small.bin")
    project = tmp_path / "project"
    project.mkdir()
    cwd, *args = _ensure_from(box, project)
    private = box.home / ".voicemode/whisper-server-files"
    assert cwd == str(private)
    assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert args[args.index("-m") + 1] == "/models/ggml-small.bin"
    assert list(project.iterdir()) == []


def test_a_relative_model_path_still_points_at_the_callers_file(tmp_path):
    box = _box(tmp_path, "models/ggml-small.bin")
    project = tmp_path / "project"
    project.mkdir()
    _, *args = _ensure_from(box, project)
    assert args[args.index("-m") + 1] == f"{project}/models/ggml-small.bin"


def test_leftover_recordings_are_removed_at_the_next_start_and_nothing_else(tmp_path):
    box = _box(tmp_path, "/models/m.bin")
    private = box.home / ".voicemode/whisper-server-files"
    private.mkdir(parents=True)
    (private / "whisper-server-20261229-1.wav").write_bytes(b"old")
    (private / "note.txt").write_text("keep")
    _ensure_from(box, tmp_path)
    assert sorted(p.name for p in private.iterdir()) == ["note.txt"]


def test_every_start_of_whisper_server_goes_through_the_one_function():
    text = SWITCH.read_text()
    assert text.count("whisper-server --host") == 1
    assert text.count('start_whisper_cpp "$wcpp_model"') == 2
