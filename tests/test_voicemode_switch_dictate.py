"""voicemode-switch dictate on|off|status: dictation at sign-in on a Mac (LaunchAgent).

Runs a COPY of the real script in a throwaway "repo" with a temporary HOME and another
LaunchAgents folder. uname, launchctl and sleep are stubs in PATH; the fake launchctl keeps what
is loaded in a folder and logs every call. What this cannot prove: that the real launchctl,
launchd and the Mac's permission lists behave as assumed here.
"""
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

if os.name == "nt":
    pytest.skip("voicemode-switch is a bash script: Mac, Linux and WSL only", allow_module_level=True)

REPO = Path(__file__).resolve().parent.parent
LABEL = "com.voicemode-local.dictation"
TARGET = f"gui/{os.getuid()}/{LABEL}"

UNAME = '#!/bin/bash\necho "$STUB_UNAME"\n'

# Loaded = the file $STUB_STATE/loaded, holding the pid (empty: loaded, no process).
# $STUB_STATE/slow = how many prints of a loaded agent come before launchd names its pid.
# $STUB_STATE/dies = how many prints name the pid before the process is gone.
LAUNCHCTL = r'''#!/bin/bash
echo "$*" >> "$STUB_STATE/calls"
loaded="$STUB_STATE/loaded"
case "$1" in
  print)
    [ -e "$loaded" ] || { echo "Could not find service" >&2; exit 113; }
    echo "$2 = {"; echo "	state = running"
    slow="$(cat "$STUB_STATE/slow" 2>/dev/null || echo 0)"
    if [ "$slow" -gt 0 ]; then echo $((slow - 1)) > "$STUB_STATE/slow"
    elif [ -s "$loaded" ]; then
      echo "	pid = $(cat "$loaded")"
      if [ -e "$STUB_STATE/dies" ]; then
        left=$(($(cat "$STUB_STATE/dies") - 1)); echo "$left" > "$STUB_STATE/dies"
        [ "$left" -gt 0 ] || : > "$loaded"
      fi
    fi
    echo "	last exit code = 0"; echo "}" ;;
  bootstrap)
    [ -e "$STUB_STATE/refuse" ] && { echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; }
    [ -e "$loaded" ] && { echo "Bootstrap failed: 37: already loaded" >&2; exit 37; }
    [ -f "$3" ] || exit 2
    echo 4242 > "$loaded" ;;
  bootout)
    [ -e "$loaded" ] || exit 3
    [ -e "$STUB_STATE/stuck" ] && { echo "Boot-out failed: 36" >&2; exit 36; }
    rm -f "$loaded" ;;
  *) exit 64 ;;
esac
'''


# The venv's Python. The switch's question whether a helper answers is counted; a loaded process
# answers it unless $STUB_STATE/silent is there ($STUB_STATE/late = how many questions go unanswered
# first). Without one the real check looks at the fake home.
PYTHON = r'''#!/bin/bash
case "$2" in *"sys.exit(0 if dictation_client.status() else 1)"*)
  echo asked >> "$STUB_STATE/asked"
  if [ -s "$STUB_STATE/loaded" ] && [ ! -e "$STUB_STATE/silent" ]; then
    late="$(cat "$STUB_STATE/late" 2>/dev/null || echo 0)"
    [ "$late" -gt 0 ] || exit 0
    echo $((late - 1)) > "$STUB_STATE/late"
  fi ;;
esac
exec "@PYTHON@" "$@"
'''


class Mac:
    def __init__(self, tmp: Path):
        self.repo, self.home, self.bin, self.state = (tmp / n for n in ("repo", "h", "bin", "state"))
        self.agents, self.site = tmp / "Agents", tmp / "site"
        for d in (self.repo / ".venv/bin", self.home, self.bin, self.state, self.site / "voice_mode"):
            d.mkdir(parents=True)
        shutil.copy(REPO / "voicemode-switch", self.repo / "voicemode-switch")
        for name in ("patches", "lib", "scripts"):
            (self.repo / name).symlink_to(REPO / name)
        self.python = self.repo / ".venv/bin/python"
        self._program(self.python, PYTHON.replace("@PYTHON@", sys.executable))
        self._program(self.bin / "uname", UNAME)
        self._program(self.bin / "launchctl", LAUNCHCTL)
        self._program(self.bin / "sleep", "#!/bin/bash\n")
        (self.site / "voice_mode/__init__.py").write_text("raise RuntimeError('not to be imported')\n")
        (self.site / "voice_mode/dictation.py").write_text("")

    @staticmethod
    def _program(path, text):
        path.write_text(text)
        path.chmod(0o755)

    @property
    def plist(self):
        return self.agents / f"{LABEL}.plist"

    @property
    def env_file(self):
        return self.home / ".voicemode/voicemode.env"

    def run(self, *args, uname="Darwin", **extra):
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "STUB_STATE": str(self.state),
               "STUB_UNAME": uname, "PYTHONPATH": str(self.site), "PYTHONDONTWRITEBYTECODE": "1",
               "VOICEMODE_LAUNCH_AGENTS_DIR": str(self.agents), **extra}
        return subprocess.run(["bash", str(self.repo / "voicemode-switch"), "dictate", *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def calls(self, verb=""):
        log = self.state / "calls"
        return [c for c in (log.read_text().splitlines() if log.exists() else []) if c.startswith(verb)]


@pytest.fixture
def mac():
    """In a short folder: the helper's socket path must fit macOS's 104 bytes (sun_path), which
    pytest's tmp_path under /private/var/folders does not."""
    with tempfile.TemporaryDirectory(prefix="vmd", dir="/tmp") as folder:
        yield Mac(Path(folder).resolve())   # as the script resolves its own folder


@pytest.fixture
def helper(mac):
    """A status endpoint like the helper's, in the fake home; its answer can be changed."""
    spec = importlib.util.spec_from_file_location("vml_test_dictation_client", REPO / "patches/dictation_client.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    (mac.home / ".voicemode").mkdir()
    answer = {"state": "idle", "message": ""}
    path = mac.home / ".voicemode/dictation.sock"
    assert len(os.fsencode(path)) < 104 - len("/private")       # /tmp is /private/tmp on a Mac
    endpoint = client.Endpoint(path, lambda: answer)
    endpoint.start()
    yield answer
    endpoint.close()


@pytest.fixture(params=[b'{"engine": "faster-whisper"}'])
def speech_server(request):
    import http.server
    import threading

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(request.param)

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()


def ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


# -- on -----------------------------------------------------------------------------------------

def test_on_writes_the_agent_the_setting_and_loads_it(mac):
    out = ok(mac.run("on"))
    assert plistlib.loads(mac.plist.read_bytes()) == {
        "Label": LABEL,
        "ProgramArguments": [str(mac.python), "-m", "voice_mode.dictation",
                             "--log", str(mac.home / ".voicemode/logs/dictation.log")],
        "RunAtLoad": True,
        "KeepAlive": False,
        "EnvironmentVariables": {"VOICEMODE_DICTATE_STT_COMMAND":
                                 json.dumps([str(mac.python), str(mac.repo / "scripts/dictate_stt.py")])},
    }
    assert mac.plist.stat().st_mode & 0o777 == 0o644     # launchd refuses one others can write
    assert mac.env_file.read_text() == "VOICEMODE_DICTATE=on\n"
    assert mac.calls("bootstrap") == [f"bootstrap gui/{os.getuid()} {mac.plist}"]
    assert f"Dictation is on: VOICEMODE_DICTATE=on in {mac.env_file}." in out
    assert f"Sign-in entry: {mac.plist}." in out
    assert "The dictation helper started (process 4242)." in out


def test_no_setting_value_reaches_the_command_line(mac):
    mac.env_file.parent.mkdir()
    mac.env_file.write_text("VOICEMODE_DICTATE_KEY=ctrl+shift+f9\nOPENAI_API_KEY=sk-secret\n")
    ok(mac.run("on", VOICEMODE_DICTATE_INSERT="type"))
    text = mac.plist.read_text().replace("VOICEMODE_DICTATE_STT_COMMAND", "")   # a program, no setting
    assert not [w for w in ("f9", "sk-secret", "type", "VOICEMODE_") if w in text]


def test_the_helper_finds_the_plists_speech_command(mac):
    """What the plist says is what dictation.native_from_env takes, and it names a program that is there."""
    ok(mac.run("on"))
    env = plistlib.loads(mac.plist.read_bytes())["EnvironmentVariables"]
    assert list(env) == ["VOICEMODE_DICTATE_STT_COMMAND"]
    code = "import dictation, os; assert dictation.native_from_env() is not None"
    subprocess.run([sys.executable, "-c", code], env={**env, "PYTHONPATH": str(REPO / "patches"),
                                                      "HOME": str(mac.home)}, check=True)
    command = json.loads(env["VOICEMODE_DICTATE_STT_COMMAND"])
    assert all(os.path.isfile(word) for word in command)


def test_on_names_the_program_and_both_permissions(mac):
    out = ok(mac.run("on"))
    program = os.path.realpath(sys.executable)
    assert "Accessibility" in out and "Microphone" in out
    assert program in out and os.path.basename(program) in out


def test_on_twice_keeps_one_agent_and_one_helper(mac):
    ok(mac.run("on"))
    out = ok(mac.run("on"))
    assert [p.name for p in mac.agents.iterdir()] == [f"{LABEL}.plist"]
    assert len(mac.calls("bootstrap")) == 1 and not mac.calls("bootout")
    assert "The dictation helper is already running." in out
    assert "To restart it: voicemode-switch dictate off, then voicemode-switch dictate on" in out
    assert mac.env_file.read_text() == "VOICEMODE_DICTATE=on\n"


def test_on_starts_a_loaded_agent_whose_helper_has_ended(mac):
    ok(mac.run("on"))
    (mac.state / "loaded").write_text("")
    assert "started (process 4242)" in ok(mac.run("on"))
    assert mac.calls("bootout") == [f"bootout {TARGET}"] and len(mac.calls("bootstrap")) == 2


def test_on_waits_a_little_for_the_process_number(mac):
    (mac.state / "slow").write_text("3")
    out = ok(mac.run("on"))
    assert "The dictation helper started (process 4242)." in out and "is not running" not in out


def test_on_says_when_no_process_comes_up(mac):
    (mac.state / "slow").write_text("9999")
    out = ok(mac.run("on"))
    assert "The dictation helper is not running" in out and "dictation.log" in out
    assert len(mac.calls("print")) < 20                         # the wait is bounded
    assert _by_hand(mac) in out


def _by_hand(mac):
    return f'"{mac.python}" -m voice_mode.dictation'


def test_on_waits_until_the_helper_answers(mac):
    (mac.state / "late").write_text("4")
    out = ok(mac.run("on"))
    assert "The dictation helper started (process 4242)." in out
    assert _by_hand(mac) not in out


def test_on_does_not_say_started_when_the_helper_ends_at_once(mac):
    """Final review B-I2: launchd names a process that then crashes."""
    (mac.state / "silent").touch()
    (mac.state / "dies").write_text("3")
    out = ok(mac.run("on"))
    assert "started (process" not in out
    assert "The dictation helper ended right after its start." in out
    assert "dictation.log" in out and _by_hand(mac) in out


def test_on_does_not_say_started_when_the_helper_never_answers(mac):
    (mac.state / "silent").touch()
    out = ok(mac.run("on"))
    assert "started (process" not in out
    assert "runs (process 4242) but does not answer" in out and _by_hand(mac) in out
    assert len((mac.state / "asked").read_text().splitlines()) < 30     # the wait is bounded


NO_SPEECH = "And dictation cannot start one"
OWN_SPEECH = "Dictation starts its own at the first press"


OWN_NAME = "faster-whisper, if its model small is already downloaded"


def own_speech(mac):
    """faster-whisper set up in the fake home (whisper-server would have to be in Homebrew's folder)."""
    python = mac.home / ".voicemode-local/faster-whisper-venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    (mac.home / ".voicemode-local/config").write_text("STT_ENGINE=faster-whisper\n")


def test_on_says_when_dictation_will_start_its_own_speech_server(mac):
    own_speech(mac)
    for _ in range(2):                                          # already running: the same
        out = ok(mac.run("on"))
        assert OWN_SPEECH in out and "faster-whisper" in out
        assert NO_SPEECH not in out and "ensure" not in out


def test_on_says_when_no_speech_server_answers_and_none_can_be_started(mac):
    for _ in range(2):
        out = ok(mac.run("on"))
        assert NO_SPEECH in out and "WHISPER_CPP_MODEL" in out and "install-mac.sh" in out
        assert OWN_SPEECH not in out


def test_a_separate_copy_names_the_installer_with_separate(mac):
    """Without the option the installer would take over the live setup."""
    command = f"{mac.repo}/install-mac.sh"
    assert command in ok(mac.run("on")) and "--separate" not in ok(mac.run("on"))
    (mac.repo / ".separate-copy").touch()
    assert f"{command} --separate" in ok(mac.run("on"))
    mac.python.unlink()
    done = mac.run("on")
    assert done.returncode == 1 and f"{command} --separate" in done.stdout + done.stderr


def test_the_speech_check_uses_the_path_launchd_gives(mac):
    """whisper-server only on the Terminal's PATH is not there for the helper."""
    model = mac.home / "m.bin"
    model.write_bytes(b"m")
    (mac.home / ".voicemode-local").mkdir()
    (mac.home / ".voicemode-local/config").write_text(f"WHISPER_CPP_MODEL={model}\n")
    mac._program(mac.bin / "whisper-server", "#!/bin/bash\n")
    out = ok(mac.run("on"))
    assert str(mac.bin / "whisper-server") not in out
    if not any(os.path.exists(f"{d}/whisper-server") for d in ("/opt/homebrew/bin", "/usr/local/bin")):
        assert NO_SPEECH in out and "whisper-server" in out


def test_on_says_nothing_of_speech_when_a_server_answers(mac, speech_server):
    mac.env_file.parent.mkdir()
    mac.env_file.write_text(f"VOICEMODE_STT_BASE_URLS={speech_server}\n")
    out = ok(mac.run("on"))
    assert NO_SPEECH not in out and OWN_SPEECH not in out


WHISPER_CPP = pytest.mark.parametrize("speech_server", [b'{"status":"ok"}'], indirect=True)
NOT_USED = "is not used: it can write your speech to a file"


def _voice_modes(mac, speech_server):
    mac.env_file.parent.mkdir()
    mac.env_file.write_text(f"VOICEMODE_STT_BASE_URLS={speech_server}\n")


@WHISPER_CPP
def test_voice_modes_whisper_cpp_is_named_and_not_used(mac, speech_server):
    """Its --convert writes the audio into a file: dictation starts its own beside it."""
    _voice_modes(mac, speech_server)
    own_speech(mac)
    out = ok(mac.run("on"))
    assert f"The speech server {speech_server} {NOT_USED}." in out and OWN_SPEECH in out
    assert "No speech server answers" not in out
    assert (f"speech server: {speech_server} {NOT_USED} (dictation starts its own at the first press: "
            f"{OWN_NAME})") in ok(mac.run("status")).splitlines()


@WHISPER_CPP
def test_with_voice_modes_whisper_cpp_and_no_own_engine_there_is_none(mac, speech_server):
    _voice_modes(mac, speech_server)
    out = ok(mac.run("on"))
    assert NOT_USED in out and NO_SPEECH in out and "WHISPER_CPP_MODEL" in out
    assert "has no speech recognition" in out
    status = ok(mac.run("status"))
    assert f"speech server: {speech_server} {NOT_USED}, and dictation cannot start one: no WHISPER_CPP" in status


@WHISPER_CPP
def test_a_server_named_for_dictation_is_used_whatever_it_is(mac, speech_server):
    mac.env_file.parent.mkdir()
    mac.env_file.write_text(f"VOICEMODE_DICTATE_STT_URLS={speech_server}\n")
    out = ok(mac.run("on"))
    assert NOT_USED not in out and NO_SPEECH not in out
    assert f"speech server: {speech_server}\n" in ok(mac.run("status"))


def test_on_reloads_an_agent_that_named_another_install(mac):
    ok(mac.run("on"))
    mac.plist.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": ["/old/python"]}))
    assert "started (process 4242)" in ok(mac.run("on"))
    assert len(mac.calls("bootout")) == 1 and len(mac.calls("bootstrap")) == 2
    assert plistlib.loads(mac.plist.read_bytes())["ProgramArguments"][0] == str(mac.python)


def test_on_beside_a_helper_started_by_hand_says_it_runs(mac, helper):
    out = ok(mac.run("on"))
    assert "The dictation helper is already running." in out and "started (process" not in out
    assert "To restart it" not in out                           # dictate off cannot stop that one
    assert mac.calls("bootstrap")


@pytest.mark.parametrize("missing", ["venv", "module"])
def test_on_without_the_setup_changes_nothing(mac, missing):
    (mac.python if missing == "venv" else mac.site / "voice_mode/dictation.py").unlink()
    done = mac.run("on")
    assert done.returncode == 1 and "install-mac.sh" in done.stdout + done.stderr
    assert not mac.plist.exists() and not mac.env_file.exists() and not mac.calls()


def test_on_says_when_launchctl_refuses(mac):
    (mac.state / "refuse").touch()
    done = mac.run("on")
    assert done.returncode == 1
    assert "The dictation helper did not start" in done.stdout and "Input/output error" in done.stdout
    assert "System Settings > General > Login Items" in done.stdout
    assert "started (process" not in done.stdout


def test_the_environment_is_ignored_and_that_is_said(mac):
    out = ok(mac.run("on", VOICEMODE_DICTATE="off"))
    assert "Note: VOICEMODE_DICTATE is set in the environment; dictation ignores it" in out
    assert ok(mac.run("status", VOICEMODE_DICTATE="off")).splitlines()[0] == "on"


# -- off ----------------------------------------------------------------------------------------

def test_off_removes_the_agent_and_boots_it_out(mac):
    ok(mac.run("on"))
    out = ok(mac.run("off"))
    assert not mac.plist.exists()
    assert mac.calls("bootout") == [f"bootout {TARGET}"]
    assert mac.env_file.read_text() == "VOICEMODE_DICTATE=off\n"
    assert f"Removed the sign-in entry {mac.plist}." in out
    assert "Stopped the dictation helper (process 4242)." in out


def test_off_twice_is_fine(mac):
    ok(mac.run("on"))
    ok(mac.run("off"))
    out = ok(mac.run("off"))
    assert "No sign-in entry to remove." in out and "No dictation helper was running." in out


def test_off_boots_out_an_agent_whose_file_is_gone(mac):
    ok(mac.run("on"))
    mac.plist.unlink()
    assert "Stopped the dictation helper (process 4242)." in ok(mac.run("off"))


def test_off_fails_when_the_helper_stays(mac):
    ok(mac.run("on"))
    (mac.state / "stuck").touch()
    done = mac.run("off")
    assert done.returncode == 1 and "The dictation helper would not stop" in done.stdout
    assert "Stopped" not in done.stdout and not mac.plist.exists()


def test_off_names_a_helper_it_did_not_start(mac, helper):
    out = ok(mac.run("off"))
    assert "A dictation helper still answers that this install did not start: it ends at sign-out." in out


# -- status: the lines of the Windows switch ----------------------------------------------------

def test_status_when_off(mac):
    assert ok(mac.run("status")).splitlines() == [
        "off", "sign-in entry: no", "helper: not running",
        "speech server: none answers, and dictation cannot start one: no WHISPER_CPP_MODEL in "
        f"{mac.home}/.voicemode-local/config", "voice home: none"]
    assert not mac.env_file.exists() and not mac.agents.exists()


def test_status_says_when_dictation_starts_its_own_speech_server(mac):
    own_speech(mac)
    ok(mac.run("on"))
    assert f"speech server: none answers (dictation starts its own at the first press: {OWN_NAME})" in \
        ok(mac.run("status")).splitlines()


@pytest.mark.parametrize("entry", ["none", "older"])
def test_status_promises_no_own_server_without_the_command_in_the_sign_in_entry(mac, entry):
    own_speech(mac)
    if entry == "older":
        mac.agents.mkdir()
        mac.plist.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": ["python"]}))
    out = ok(mac.run("status"))
    assert "starts its own at the first press" not in out
    assert "speech server: none answers (dictation can start its own after: voicemode-switch dictate on)" in \
        out.splitlines()


def test_status_without_a_word_is_the_same(mac):
    assert mac.run().stdout == mac.run("status").stdout


def test_status_when_on_names_the_process(mac):
    ok(mac.run("on"))
    lines = ok(mac.run("status")).splitlines()
    assert lines[:3] == ["on", f"sign-in entry: yes ({mac.plist})", "helper: running (process 4242)"]


def test_status_shows_the_helpers_problem_and_note(mac, helper):
    helper.update(message="Ctrl+Shift+Space is taken", lasting=True)
    out = ok(mac.run("status"))
    assert "helper: running\n" in out and "helper problem: Ctrl+Shift+Space is taken\n" in out
    helper.update(lasting=False)
    assert "helper note: Ctrl+Shift+Space is taken\n" in ok(mac.run("status"))


def test_status_names_the_speech_server_and_the_voice_home_from_the_file_only(mac, speech_server):
    mac.env_file.parent.mkdir()
    mac.env_file.write_text(f"VOICEMODE_STT_BASE_URLS={speech_server}\nVOICEMODE_DICTATE_VOICE_HOME={mac.home}/v\n")
    # launchd gives the helper none of this shell's settings, so status leaves them out too.
    out = ok(mac.run("status", VOICEMODE_DICTATE_STT_URLS="http://127.0.0.1:1/v1"))
    assert f"speech server: {speech_server}\n" in out and f"voice home: {mac.home}/v\n" in out


# -- not a Mac, wrong words, help ---------------------------------------------------------------

@pytest.mark.parametrize("word", ["on", "off", "status"])
@pytest.mark.parametrize("wsl", [True, False])
def test_elsewhere_it_says_so_and_changes_nothing(mac, word, wsl):
    done = mac.run(word, uname="Linux", **({"WSL_DISTRO_NAME": "Ubuntu"} if wsl else {}))
    said = done.stdout + done.stderr
    assert done.returncode == 1 and "for a Mac" in said and "Nothing was changed" in said
    assert (f"voicemode_native.py dictate {word}" in said) is wsl
    assert not mac.calls() and not mac.agents.exists() and list(mac.home.iterdir()) == []


def test_an_unknown_word_is_an_error(mac):
    done = mac.run("maybe")
    assert done.returncode == 2 and "dictate [on|off|status]" in done.stdout + done.stderr
    assert not mac.calls()


def test_the_command_list_names_dictate():
    text = (REPO / "voicemode-switch").read_text()
    assert "dictate [on|off|status]" in text.split('echo "Commands:"')[1]
