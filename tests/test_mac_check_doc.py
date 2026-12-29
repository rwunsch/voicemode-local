"""docs/dictation/mac-check.md: the check a Mac in daily use can run.

The commands are taken from the document and run here against the real voicemode-switch, with the
stand-ins of test_voicemode_switch_dictate (uname, launchctl, sleep) and a throwaway HOME. What this
proves: the backup and restore commands bring the shared files back, and no command touches Claude
Code. What it cannot prove: BSD tools, bash 3.2, zsh, Homebrew, macOS permissions.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

if os.name == "nt":
    pytest.skip("a Mac's checklist: bash only", allow_module_level=True)

from test_install_mac import BASH4_ONLY  # noqa: E402
from test_voicemode_switch_dictate import Mac  # noqa: E402

DOC = Path(__file__).resolve().parent.parent / "docs/dictation/mac-check.md"
TEXT = DOC.read_text(encoding="utf-8")
BLOCKS = re.findall(r"^```bash\n(.*?)^```$", TEXT, re.S | re.M)


def block(having):
    (found,) = [b for b in BLOCKS if having in b]
    return found


SETUP, KEEP = block("look\n"), block("each keep\n")
OFF, BACK = block("STILL LOADED"), block("each putback")
MODEL = block("STT_ENGINE=whisper-cpp")


# --- what the commands may not do ---------------------------------------------------------

def test_the_installer_is_only_run_as_a_separate_copy():
    # Fails if a step runs the installer that registers the MCP server and writes settings.json.
    runs = [line for b in BLOCKS for line in b.splitlines() if "install-mac.sh" in line]
    assert runs and all("--separate" in line for line in runs), runs


def test_no_command_changes_claude_or_the_live_services():
    for line in (line for b in BLOCKS for line in b.splitlines()):
        assert not re.search(r"\bclaude\s+(mcp|config)\b|\bcd\s", line), line
        if "/.claude" in line:
            assert re.match(r'\s*(cksum |print\("voicemode MCP:)', line), line           # read only
        used = re.search(r'voicemode-switch"\s+(\S+)(?:\s+(\w+))?', line)
        if used:
            assert used.group(1) == "dictate" or used.group(1) == "mute" or \
                used.groups() == ("pill", "status"), line


def test_every_command_parses_and_uses_nothing_a_mac_lacks():
    for b in BLOCKS:
        done = subprocess.run(["bash", "-n"], input=b, capture_output=True, text=True)
        assert done.returncode == 0, (done.stderr, b)
        assert not [why for pattern, why in BASH4_ONLY if re.search(pattern, b)], b


# --- backup and restore, run -----------------------------------------------------------------

@pytest.fixture
def mac():
    with tempfile.TemporaryDirectory(prefix="vmc", dir="/tmp") as folder:   # short: the socket path
        m = Mac(Path(folder).resolve())
        for name in ("brew", "sw_vers", "pgrep", "pkill", "lsof"):   # pkill: never the real one
            m._program(m.bin / name, "#!/bin/bash\n")
        yield m


def bash(mac, script):
    env = {"HOME": str(mac.home), "PATH": f"{mac.bin}:/usr/bin:/bin", "STUB_STATE": str(mac.state),
           "STUB_UNAME": "Darwin", "PYTHONPATH": str(mac.site), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120)


def tree(home):
    """Every file of the home folder but the check's own, with content, mode and time."""
    return {str(p.relative_to(home)): (os.readlink(p) if p.is_symlink() else p.read_bytes(), p.lstat().st_mode,
                                       p.lstat().st_mtime_ns)
            for p in home.rglob("*")
            if (p.is_symlink() or p.is_file()) and not p.relative_to(home).parts[0].startswith("dictation-check")}


LIVE = {
    ".voicemode/voicemode.env": "# mine\n# VOICEMODE_BASE_DIR=~/.voicemode\nVOICEMODE_VOICES=am_puck\nOPENAI_API_KEY=sk-1",
    ".voicemode/voicemode.env.lock": "",
    ".voicemode/pill/mic-mute.json": '{"on": true, "revision": 7}',
    ".voicemode/logs/dictation.log": "old line\n",
    ".voicemode-local/config": "WHISPER_CPP_MODEL=/m.bin\n",
    ".claude/settings.json": '{"permissions": {}}',
    ".claude.json": '{"mcpServers": {"voicemode": {"command": "/live/voicemode-mcp"}}}',
}


@pytest.mark.parametrize("live", [LIVE, {}], ids=["files there", "nothing there"])
def test_the_check_puts_every_file_back(mac, live):
    # Fails if a file the switch, the helper or a step writes is missing from the backup, or a
    # file that was not there before stays.
    for name, text in live.items():
        (mac.home / name).parent.mkdir(parents=True, exist_ok=True)
        (mac.home / name).write_text(text)
        (mac.home / name).chmod(0o600)
    before = tree(mac.home)
    done = bash(mac, SETUP)
    assert done.stdout == "looked\n" and not done.stderr
    assert tree(mac.home) == before
    done = bash(mac, '. "$HOME/dictation-check/names.sh"\n' + KEEP)
    assert "DIFFERENT" not in done.stdout and done.stdout.count("as before") == 8, done.stdout + done.stderr
    assert tree(mac.home) == before

    (mac.home / "dictation-check-repo").symlink_to(mac.repo)
    during = bash(mac, '. "$HOME/dictation-check/names.sh"\n' + "\n".join([
        MODEL.replace("PUT THE PATH HERE", "$R/voicemode-switch"), 'again VOICEMODE_DICTATE_INSERT=type; cat "$V/voicemode.env"; each same',
        'mkdir -p "$V/logs"; echo new >> "$L"; touch "$V/dictation.lock" "$V/dictation.sock"',
        '"$R/voicemode-switch" mute on; "$R/voicemode-switch" mute off', block('{"until"').replace("sleep 1", ":"),
        'printf x > "$V/pill/listening.json"']))
    assert "VOICEMODE_DICTATE_INSERT=type\nVOICEMODE_DICTATE=on\n" in during.stdout, during.stdout + during.stderr
    assert "DIFFERENT" in during.stdout and tree(mac.home) != before
    assert (mac.home / "Library/LaunchAgents/com.voicemode-local.dictation.plist").is_file()

    done = bash(mac, OFF + BACK)
    assert "STILL LOADED" not in done.stdout and "DIFFERENT" not in done.stdout, done.stdout
    assert "NO BACKUP" not in done.stdout and "others as before" in done.stdout
    assert tree(mac.home) == before


def test_without_a_backup_nothing_is_overwritten_or_removed(mac):
    # Fails if restoring before step 2 deletes the owner's settings.
    env = mac.env_file
    env.parent.mkdir()
    env.write_text("MINE=1\n")
    done = bash(mac, SETUP + "each putback\nsettings X=1\n")
    assert env.read_text() == "MINE=1\n" and "NO BACKUP" in done.stdout


def test_look_stops_on_a_mac_where_the_check_would_not_be_clean(mac):
    plist = mac.home / "Library/LaunchAgents/com.voicemode-local.dictation.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("")
    mac.env_file.parent.mkdir()
    mac.env_file.write_text("export VOICEMODE_BASE_DIR=/elsewhere\n")
    (mac.state / "loaded").write_text("1")
    out = bash(mac, SETUP).stdout
    assert out.count("STOP") == 3 and "VOICEMODE_BASE_DIR" in out and "set up already" in out


def test_step_2_twice_keeps_the_first_backup(mac):
    # Fails if a second run, in the middle of the check, replaces what was there before it.
    mac.env_file.parent.mkdir()
    mac.env_file.write_text("MINE=1\n")
    mac._program(mac.bin / "brew", '#!/bin/bash\ncat "$STUB_STATE/brew"\n')
    (mac.state / "brew").write_text("ffmpeg 7\n")
    names = '. "$HOME/dictation-check/names.sh"\n'
    bash(mac, SETUP)
    assert "STOP" not in bash(mac, names + KEEP).stdout
    folder = mac.home / "dictation-check/before"
    first = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert {"names.txt", "others.txt", "brew.txt", "voicemode.env"} <= set(first) and first["brew.txt"] == b"ffmpeg 7\n"
    mac.env_file.write_text("CHANGED=1\n")
    (mac.home / ".voicemode/new").touch()
    (mac.home / ".claude.json").write_text('{"mcpServers": {"voicemode": {"command": "/x"}}}')
    (mac.state / "brew").write_text("whisper-cpp 1\n")
    assert "STOP" in bash(mac, names + KEEP).stdout
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == first


def test_step_4_writes_only_a_model_that_is_there(mac):
    # Fails if the unfilled placeholder, or a mistyped path, goes into the shared config.
    bash(mac, SETUP)
    done = bash(mac, '. "$HOME/dictation-check/names.sh"\n' + MODEL)
    assert "STOP" in done.stdout and not (mac.home / ".voicemode-local").exists()


def test_others_names_the_mcp_command_without_its_env(mac):
    # Fails if another launcher than voicemode-mcp goes unseen, or a key reaches the output.
    bash(mac, SETUP)
    config = mac.home / ".claude.json"
    seen = []
    for text in ('{"mcpServers": {"voicemode": {"command": "uvx", "args": ["voice-mode"], "env": {"OPENAI_API_KEY": "sk-1"}}}}',
                 '{"mcpServers": {"voicemode": {"command": "/a/voicemode-mcp"}}}', '{"mcpServers": {}}', "{broken sk-1"):
        config.write_text(text)
        done = bash(mac, '. "$HOME/dictation-check/names.sh"\nothers')
        assert "sk-1" not in done.stdout + done.stderr
        seen.append(done.stdout)
    assert "uvx" in seen[0] and "voice-mode" in seen[0] and "/a/voicemode-mcp" in seen[1]
    assert len(set(seen)) == 4 and "STOP" in seen[3] and "STOP" not in "".join(seen[:3])


def test_brew_removes_only_the_named_packages():
    # Fails if the advice lets Homebrew's autoremove take packages of the owner with it.
    lines = [line for line in TEXT.splitlines() if "brew uninstall" in line]
    assert lines and all("HOMEBREW_NO_AUTOREMOVE=1 brew uninstall NAME" in line for line in lines), lines


def test_step_48_ends_helpers_started_by_hand():
    # Fails if a helper from step 46 outlives the check, or its settings stay in the Terminal. The
    # brackets keep the pattern from matching a shell that has this very command on its command line.
    assert "unset VOICEMODE_DICTATE_STT_URLS VOICEMODE_DICTATE_STT_COMMAND\n" in OFF
    ends, looks = re.search(r"pkill -f '(.*)'\n", OFF), re.search(r"pgrep -fl '(.*voice_mode.*|\[v\].*)'\n", OFF)
    assert ends and looks and ends.group(1) == looks.group(1)
    started = [line for b in BLOCKS for line in b.splitlines() if "voice_mode" in line and line.endswith("&")]
    assert len(started) == 4                      # 46a to 46d
    for line in [*started, "python3.12 -m voice_mode.dictation --log x"]:
        assert re.search(ends.group(1), line), line
    assert not re.search(ends.group(1), OFF)
    assert OFF.index("dictate off") < OFF.index("pkill") < OFF.index("pgrep")
