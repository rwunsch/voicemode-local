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


SETUP, KEEP = block("look\n"), block("&& each keep")
OFF, BACK = block("STILL LOADED"), block("each putback")


# --- what the commands may not do ---------------------------------------------------------

def test_the_installer_is_only_run_as_a_separate_copy():
    # Fails if a step runs the installer that registers the MCP server and writes settings.json.
    runs = [line for b in BLOCKS for line in b.splitlines() if "install-mac.sh" in line]
    assert runs and all("--separate" in line for line in runs), runs


def test_no_command_changes_claude_or_the_live_services():
    for line in (line for b in BLOCKS for line in b.splitlines()):
        assert not re.search(r"\bclaude\s+(mcp|config)\b|\bcd\s", line), line
        if "/.claude" in line:
            assert re.match(r"\s*(cksum|grep -o) ", line), line           # read only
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
        for name in ("brew", "sw_vers", "pgrep", "lsof"):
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
        block('printf \'\\nSTT_ENGINE'), 'again VOICEMODE_DICTATE_INSERT=type; cat "$V/voicemode.env"; each same',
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
